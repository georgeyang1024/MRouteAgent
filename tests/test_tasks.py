import asyncio
import json
import random
import time

import httpx
import pytest
from mcp import Client

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent
from mrouteagent.mcp_server import McpFace
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import RESTART_REASON, TaskManager


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


def slow_tool(seconds=30, marker="started"):
    return sse(tool_calls=[{"name": "bash", "arguments": {"command": f"touch {marker}; sleep {seconds}; touch finished"}}])


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_submit_wait_success(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("result text")]}))
    await tm.start()
    receipt = tm.submit("go", str(tmp_path), "tester")
    assert receipt.startswith("rcpt_") and tm.get(receipt)["status"] in ("queued", "running")
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "result text"
    assert [e["data"]["status"] for e in db.list_events(receipt) if e["type"] == "status"] == ["queued", "running", "succeeded"]
    await tm.stop()


async def test_wait_returns_current_status_on_timeout(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [slow_tool()]}))
    await tm.start()
    receipt = tm.submit("go", str(tmp_path))
    task = await tm.wait(receipt, 0.3)
    assert task["status"] == "running"
    tm.cancel(receipt)
    await tm.stop()


async def test_concurrency_limit_and_queue_position(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_concurrency", 2)
    tm = manager(db, FakeLLM({"m": [slow_tool()]}))
    await tm.start()
    receipts = [tm.submit(f"task {i}", str(tmp_path)) for i in range(4)]
    await until(lambda: len(tm.running) == 2)
    assert [tm.get(r)["status"] for r in receipts].count("queued") == 2
    assert tm.get(receipts[2])["queue_position"] == 1 and tm.get(receipts[3])["queue_position"] == 2
    tm.cancel(receipts[0])  # frees a slot, the next queued task starts
    await until(lambda: tm.get(receipts[2])["status"] == "running")
    assert tm.get(receipts[3])["queue_position"] == 1
    await tm.stop()


async def test_cancel_running_kills_command_and_marks_cancelled(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [slow_tool(seconds=2)]}))
    await tm.start()
    receipt = tm.submit("go", str(tmp_path))
    await until(lambda: (tmp_path / "started").exists())
    tm.cancel(receipt)
    await until(lambda: tm.get(receipt)["status"] == "cancelled")
    await asyncio.sleep(2.3)
    assert not (tmp_path / "finished").exists()  # the shell was killed, not left running
    await tm.stop()


async def test_cancel_queued(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_concurrency", 1)
    tm = manager(db, FakeLLM({"m": [slow_tool()]}))
    await tm.start()
    first, second = tm.submit("a", str(tmp_path)), tm.submit("b", str(tmp_path))
    assert tm.cancel(second)["status"] == "cancelled"
    assert second not in tm.queue
    tm.cancel(first)
    await tm.stop()


async def test_time_limit_lets_the_step_finish_then_concludes(db, tmp_path):
    """The time limit is soft (ADR 0103): the command in progress runs to its
    end, then the model is told to stop and its answer is the conclusion."""
    add_model(db, "m")
    db.set_setting("task_timeout_s", 0.5)
    fake = FakeLLM({"m": [slow_tool(seconds=1), sse("wrapped up")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = tm.submit("go", str(tmp_path))
    task = await tm.wait(receipt, 10)
    assert task["status"] == "over_limit" and task["result"] == "wrapped up"
    assert task["error"] == "Reached the time limit of 0.5 seconds."
    assert (tmp_path / "finished").exists()  # the step in progress was not cut off
    assert "time limit of 0.5 seconds" in fake.requests[-1]["messages"][-1]["content"]
    assert [e["data"] for e in db.list_events(receipt) if e["type"] == "over_limit"] == [{"kind": "time", "limit": 0.5}]
    await tm.stop()


async def test_the_hours_the_computer_slept_do_not_count_toward_the_limit(db, tmp_path, monkeypatch):
    """The time limit counts the time the turn ran (ADR 0103, runclock): the
    wall clock jumping ten hours ahead mid-turn - the computer slept - does
    not put the turn over its limit, and its delivery time leaves the night out."""
    add_model(db, "m")
    db.set_setting("task_timeout_s", 5)
    real = time.time
    slept = {"s": 0.0}
    monkeypatch.setattr(time, "time", lambda: real() + slept["s"])

    def fall_asleep(_body):
        slept["s"] = 10 * 3600
        return slow_tool(seconds=0.1)

    tm = manager(db, FakeLLM({"m": [fall_asleep, sse("all done")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 10)
    assert task["status"] == "succeeded" and task["result"] == "all done"
    assert not [e for e in db.list_events(task["id"]) if e["type"] == "over_limit"]
    assert [r["ms"] < 60_000 for r in db.all("SELECT ms FROM model_delivery")] == [True]
    await tm.stop()


async def test_a_turn_that_does_not_wrap_up_is_stopped_after_the_grace(db, tmp_path, monkeypatch):
    """The hard stop is the backstop: past the limit plus the longest command
    and the wrap-up grace, the turn is stopped without a conclusion."""
    import mrouteagent.tasks as tasks_module
    monkeypatch.setattr(tasks_module, "WRAP_UP_GRACE_S", 0.3)
    add_model(db, "m")
    db.set_setting("task_timeout_s", 0.3)
    db.set_setting("command_timeout_max_s", 0)
    tm = manager(db, FakeLLM({"m": [slow_tool(seconds=3)]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "over_limit" and task["result"] is None
    assert task["error"].startswith("Reached the time limit of 0.3 seconds.") and "stopped" in task["error"]
    await asyncio.sleep(3.2)
    assert not (tmp_path / "finished").exists()  # the command was killed
    await tm.stop()


async def test_chat_turns_have_their_own_time_limit(db, tmp_path):
    # ADR 0047: chat messages follow chat_timeout_s (default 0 = no limit), not
    # the AgentTask limit; a session's own timeout_s comes before the setting.
    add_model(db, "m")
    db.set_setting("task_timeout_s", 0.5)  # AgentTasks only
    tm = manager(db, FakeLLM({"m": [slow_tool(seconds=1), sse("done"), slow_tool(seconds=1), sse("stop one"),
                                    slow_tool(seconds=1), sse("stop two"), sse("own")]}))
    await tm.start()
    assert db.get_setting("chat_timeout_s") == 0
    sid = tm.create_session(str(tmp_path))
    turn = await tm.wait(tm.send(sid, "go"), 5)
    assert turn["status"] == "succeeded" and turn["result"] == "done"  # ran past 0.5 s
    db.set_setting("chat_timeout_s", 0.5)
    turn = await tm.wait(tm.send(sid, "again"), 5)
    assert turn["status"] == "over_limit" and "0.5 seconds" in turn["error"] and turn["result"] == "stop one"
    opts = json.loads(db.get_session(sid)["options"])
    db.update_session(sid, options=json.dumps({**opts, "timeout_s": 0.3}))  # the session's own limit wins
    turn = await tm.wait(tm.send(sid, "once more"), 5)
    assert turn["status"] == "over_limit" and "0.3 seconds" in turn["error"] and turn["result"] == "stop two"
    db.update_session(sid, options=json.dumps({**opts, "timeout_s": 0}))  # 0 lifts it, setting or not
    turn = await tm.wait(tm.send(sid, "last"), 5)
    assert turn["status"] == "succeeded" and turn["result"] == "own"
    await tm.stop()


async def test_restart_fails_running_and_resumes_queued(db, tmp_path):
    add_model(db, "m")
    db.insert_task("was_running", "a", str(tmp_path), "")
    db.update_task("was_running", status="running")
    db.insert_task("was_queued", "b", str(tmp_path), "")
    tm = manager(db, FakeLLM({"m": [sse("ran after restart")]}))
    await tm.start()
    assert db.get_task("was_running")["status"] == "failed"
    assert db.get_task("was_running")["error"] == RESTART_REASON
    task = await tm.wait("was_queued", 5)
    assert task["status"] == "succeeded" and task["result"] == "ran after restart"
    await tm.stop()


async def test_graceful_stop_marks_running_as_interrupted(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [slow_tool()]}))
    await tm.start()
    receipt = tm.submit("go", str(tmp_path))
    await until(lambda: (tmp_path / "started").exists())
    await tm.stop()
    assert db.get_task(receipt)["status"] == "failed" and db.get_task(receipt)["error"] == RESTART_REASON


async def test_retention_purges_old_finished_tasks(db, tmp_path):
    db.insert_task("old", "a", str(tmp_path), "")
    db.update_task("old", status="succeeded")
    db.add_event("old", "status", {"status": "succeeded"})
    db.update_session("s_old", updated_at=1.0)
    db.insert_task("new", "b", str(tmp_path), "")
    db.update_task("new", status="succeeded")
    db.insert_task("old_but_running", "c", str(tmp_path), "")
    db.update_task("old_but_running", status="running")
    db.update_session("s_old_but_running", updated_at=1.0)
    assert db.purge_older_than(30) == 1
    assert db.get_task("old") is None and db.list_events("old") == [] and db.get_session("s_old") is None
    assert db.get_task("new") is not None and db.get_task("old_but_running") is not None


def test_usage_rows_go_with_their_session(db, tmp_path):
    """The statistics cover the sessions that exist, the recycle bin included
    (ADR 0038): a usage row is deleted with the session of its task."""
    for name in ("old", "new", "binned"):
        db.insert_task(name, "a", str(tmp_path), "")
        db.update_task(name, status="succeeded")
        db.log_model_usage(time.time(), name, f"s_{name}", "fake/m", 10, 10)
    db.update_session("s_old", updated_at=1.0)
    db.soft_delete_session("s_binned")
    usage = lambda: sorted(r["task_id"] for r in db.all("SELECT task_id FROM model_usage"))
    assert db.purge_older_than(30) == 1
    assert usage() == ["binned", "new"]  # in the recycle bin it still counts
    db.purge_session("s_binned")  # removed for good by hand
    assert usage() == ["new"]


def test_usage_sweep_drops_rows_of_deleted_tasks(db, tmp_path):
    db.insert_task("kept", "a", str(tmp_path), "")
    db.log_model_usage(time.time(), "kept", "s_kept", "fake/m", 10, 10)
    db.log_model_usage(time.time(), "gone", None, "fake/m", 10, 10)  # its session was deleted before usage followed
    db.log_model_usage(1.0, None, None, "fake/m", 10, 10)  # names no task, older than the retention
    db.log_model_usage(time.time(), None, None, "fake/m", 10, 10)
    assert db.sweep_model_usage(30) == 2
    assert [r["task_id"] for r in db.all("SELECT task_id FROM model_usage ORDER BY id")] == ["kept", None]


# -- through MCP ---------------------------------------------------------------
def text(result):
    return result.content[0].text


def ids_of(result):
    """The task ids from an submit_tasks reply."""
    line = next(l for l in text(result).splitlines() if l.startswith("ids: "))
    return json.loads(line[5:])


async def test_mcp_execute_wait_status_cancel(db, tmp_path):
    add_model(db, "m")
    report = "## Conclusion\nchecked things\n## Evidence\nnone"
    tm = manager(db, FakeLLM({"m": [sse(report)]}))
    await tm.start()
    face = McpFace(db, tm)
    async with Client(face.server) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        assert names == ["submit_tasks", "wait", "status", "cancel", "generate_conclusion", "send_message"]

        r = await client.call_tool("submit_tasks", {"tasks": [{"prompt": "check things"}], "cwd": str(tmp_path)})
        assert not r.is_error
        (task_id,) = ids_of(r)

        done = text(await client.call_tool("wait", {"ids": [task_id], "timeout_s": 5}))
        assert done.startswith(f"1 of 1 tasks finished.\n\n### {task_id}\nstatus: succeeded\n\n{report}")
        # the caller gets status and result only: no model, rounds, timing or usage
        for word in ("model", "rounds", "tokens", "duration"):
            assert word not in done.lower()
        assert text(await client.call_tool("status", {"ids": [task_id]})) == done

        r = await client.call_tool("status", {"ids": ["rcpt_missing"]})
        assert r.is_error and "not found" in text(r)
        r = await client.call_tool("submit_tasks", {"tasks": [{"prompt": "x"}], "cwd": "relative/dir"})
        assert r.is_error and "absolute path" in text(r)
        r = await client.call_tool("submit_tasks", {"tasks": [{"prompt": "x"}]})
        assert r.is_error and "`cwd` is required" in text(r)
        r = await client.call_tool("wait", {})
        assert r.is_error
    await tm.stop()


async def test_mcp_failed_task_reports_reason(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [httpx.Response(500, text="kaput")]}))
    await tm.start()
    async with Client(McpFace(db, tm).server) as client:
        ids = ids_of(await client.call_tool("submit_tasks", {"tasks": [{"prompt": "x"}], "cwd": str(tmp_path)}))
        out = text(await client.call_tool("wait", {"ids": ids, "timeout_s": 5}))
        assert "status: failed" in out and "No further model is available" in out and "kaput" in out
    await tm.stop()


async def test_mcp_tool_descriptions_are_editable(db, tmp_path, monkeypatch):
    from mrouteagent import agents
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(tmp_path / "agents"))
    tm = manager(db, FakeLLM({}))
    face = McpFace(db, tm)
    async with Client(face.server) as client:
        before = {t.name: t.description for t in (await client.list_tools()).tools}
        assert "Independent tasks in one batch start together" in before["submit_tasks"]
        db.set_setting("task_tool_descriptions", {"submit_tasks": "Custom text."})
        await face.notify_tools_changed()
        after = {t.name: t.description for t in (await client.list_tools(cache_mode="refresh")).tools}
        assert after["submit_tasks"] == "Custom text." and after["wait"] == before["wait"]


# -- delivery flow: turns that ran out of time (ADR 0099) ----------------------
def deliveries(db):
    return db.all("SELECT * FROM model_delivery")


async def test_a_turn_whose_only_model_timed_out_is_not_a_delivery(db, tmp_path):
    """A call that times out is retried once on the same model (ADR 0102);
    that retry voids the delivery even though the wait was real (ADR 0099,
    0100). Task-limit timeouts, which never retry, still count as deliveries."""
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [httpx.ReadTimeout("read timed out")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "failed"
    assert json.loads(db.get_task(task["id"])["models"]) == ["fake/m"]
    assert deliveries(db) == []
    await tm.stop()


async def test_a_task_that_ran_out_of_its_time_is_a_delivery(db, tmp_path):
    """A turn the task limit cut off has no final answer, but the wait counts:
    the whole wall-clock time from `started_at` goes in (ADR 0099)."""
    add_model(db, "m")
    db.set_setting("task_timeout_s", 0.4)
    tm = manager(db, FakeLLM({"m": [slow_tool(seconds=1), sse("wrapped up")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "over_limit"
    rows = deliveries(db)  # logged once, when the turn went over its time
    assert [(r["model"], r["task_id"]) for r in rows] == [("fake/m", task["id"])]
    assert 900 <= rows[0]["ms"] < 3000
    await tm.stop()


async def test_a_chat_turn_that_ran_out_of_its_time_is_a_delivery(db, tmp_path):
    """A chat message follows chat_timeout_s (ADR 0047); timing it out is the
    same wait, so it goes into the same flow (ADR 0099)."""
    add_model(db, "m")
    db.set_setting("chat_timeout_s", 0.4)
    tm = manager(db, FakeLLM({"m": [slow_tool(seconds=1), sse("wrapped up")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    turn = await tm.wait(tm.send(sid, "go"), 5)
    assert turn["status"] == "over_limit"
    assert [r["session_id"] for r in deliveries(db)] == [sid]
    assert db.get_task(turn["id"])["exchange"] == 1  # over the limit still counts (ADR 0103)
    await tm.stop()


async def test_a_turn_that_timed_out_after_switching_models_is_not_a_delivery(db, tmp_path):
    """The wait cannot be pinned on one model when the turn moved on (ADR 0052,
    0099): the switch keeps it out even though it ended in a timeout."""
    add_model(db, "a", tier=1)
    add_model(db, "b", tier=9)
    db.set_setting("task_timeout_s", 1.0)
    # two failures on a cool it down and move the turn to b
    tm = manager(db, FakeLLM({"a": [httpx.ReadTimeout("read timed out")],
                              "b": [slow_tool(seconds=1.5), sse("wrapped up")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 10)
    assert task["status"] == "over_limit"
    assert json.loads(db.get_task(task["id"])["models"]) == ["fake/a", "fake/b"]
    assert deliveries(db) == []
    await tm.stop()


async def test_a_turn_that_timed_out_and_retried_is_not_a_delivery(db, tmp_path):
    """The fixed same-model retry keeps the turn out of the delivery flow
    (ADR 0099, 0100): only a turn that never retried records its wait."""
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [httpx.ReadTimeout("read timed out")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "failed"
    assert json.loads(db.get_task(task["id"])["models"]) == ["fake/m"]
    assert deliveries(db) == []
    await tm.stop()


async def test_a_turn_that_failed_for_a_reason_other_than_a_timeout_is_not_a_delivery(db, tmp_path):
    """A connection error is no wait: only timeouts joined the flow (ADR 0099)."""
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [httpx.ConnectError("no route to host")]}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "failed"
    assert deliveries(db) == []
    await tm.stop()


async def test_a_turn_that_ended_before_choosing_a_model_is_not_a_delivery(db, tmp_path):
    """No model, nothing to attribute the time to: no row (ADR 0099)."""
    tm = manager(db, FakeLLM({}))
    await tm.start()
    task = await tm.wait(tm.submit("go", str(tmp_path)), 5)
    assert task["status"] == "failed" and "No model is available" in task["error"]
    assert deliveries(db) == []
    await tm.stop()


def test_generation_records_go_with_their_session(db, tmp_path):
    """The data retention covers the image/video generation records (ADR 0106)."""
    from mrouteagent.integrations import event_keep_days
    db.insert_task("t", "a", str(tmp_path), "")
    sid = db.get_task("t")["session_id"]
    now = time.time()
    for job, session, status in (("g_live", sid, "succeeded"), ("g_gone", "s_gone", "failed"),
                                 ("g_busy", "s_gone", "running")):
        db.execute("INSERT INTO gen_jobs(id, session_id, kind, status, created_at) VALUES(?, ?, 'image', ?, ?)",
                   (job, session, status, now))
    assert db.sweep_gen_jobs() == 1
    assert sorted(r["id"] for r in db.all("SELECT id FROM gen_jobs")) == ["g_busy", "g_live"]
    # integration events: 7 days (the retention is never shorter)
    db.set_setting("retention_days", 30)
    assert event_keep_days(db) == 7
    db.execute("INSERT INTO integration_events(ts, source, conversation, session_id, task_id, type, data) "
               "VALUES(?, 'dingtalk', 'c', '', '', 'reply', '{}'), (?, 'dingtalk', 'c', '', '', 'reply', '{}')",
               (now - 8 * 86400, now))
    assert db.purge_integration_events(event_keep_days(db)) == 1


def test_the_data_retention_stays_within_7_to_365_days(db):
    """An older install may have saved any number of days (ADR 0106)."""
    assert db.retention_days() == 30  # the default
    for saved, used in ((3, 7), (1, 7), (400, 365), (365, 365), (45, 45)):
        db.set_setting("retention_days", saved)
        assert db.retention_days() == used
    db.set_setting("retention_days", 3)
    db.fit_retention()
    assert db.get_setting("retention_days") == 7
