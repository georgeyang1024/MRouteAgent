"""Appended messages for AgentTasks and reopening ended ones (ADR 0123).

`send_message(id, message)` queues a message for a queued or running task and
reopens a final one; the message is delivered between steps as its own user
message carrying the fixed `[Message from the caller]` marker.
"""

import asyncio
import json
import random
import time

import httpx

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent
from mrouteagent.defaults import CALLER_MESSAGE_MARKER, CALLER_MESSAGE_RULES
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import REOPEN_MAX_AGE_S, TaskManager


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


def bash_sleep(seconds):
    return sse(tool_calls=[{"name": "bash", "arguments": {"command": f"sleep {seconds}"}}])


async def submit(tm, tmp_path, prompt="go"):
    text, is_error = await tm.tools.call(
        "submit_tasks", {"tasks": [{"prompt": prompt}], "cwd": str(tmp_path)})
    assert not is_error, text
    return json.loads(next(l for l in text.splitlines() if l.startswith("ids: "))[5:])[0]


async def send(tm, receipt, message, **kw):
    return await tm.tools.call("send_message", {"id": receipt, "message": message}, **kw)


# -- sending while queued / running -----------------------------------------

async def test_running_task_reads_the_message_after_its_current_step(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [bash_sleep(0.4), sse("after the message")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "first task")
    await until(lambda: len(fake.requests) == 1)
    text, is_error = await send(tm, receipt, "change course now", caller="claude-code 1.2")
    assert not is_error and "after the current step" in text and "`wait`" in text

    # the status tool reports the waiting message while the step is running
    status, _ = await tm.tools.call("status", {"ids": [receipt]})
    assert "status: running" in status and "queued_messages: 1" in status

    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "after the message"
    # The message was not in the first step's context, and was its own user
    # message in the next step, after the tool result, in send order.
    second = fake.requests[1]["messages"]
    assert any(m["role"] == "user" and "change course now" in (m.get("content") or "") for m in second)
    msg = next(m for m in second if m["role"] == "user" and "change course now" in m["content"])
    assert msg["content"].startswith(CALLER_MESSAGE_MARKER)
    assert second[-1] == msg
    events = [e for e in db.list_events(receipt) if e["type"] == "caller_message"]
    assert len(events) == 1 and events[0]["data"]["sender"] == "claude-code 1.2"
    assert events[0]["data"]["content"] == "change course now"
    await tm.stop()


async def test_a_queued_task_reads_its_messages_at_start_after_the_instruction(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_concurrency", 1)

    def script(body):
        if body["messages"][-1]["role"] == "user" and "blocker" in body["messages"][-1]["content"]:
            if any(m["role"] == "tool" for m in body["messages"]):
                return sse("blocker done")
            return bash_sleep(0.4)
        if "queued task" in (body["messages"][-1].get("content") or "") or any(
                "queued task" in (m.get("content") or "") for m in body["messages"]):
            return sse("queued done")
        return sse("other done")

    fake = FakeLLM({"m": [script]})
    tm = manager(db, fake)
    await tm.start()
    blocker = await submit(tm, tmp_path, "blocker")
    await until(lambda: len(fake.requests) == 1)
    receipt = await submit(tm, tmp_path, "queued task")
    assert tm.get(receipt)["status"] == "queued"
    text1, e1 = await send(tm, receipt, "first hint")
    text2, e2 = await send(tm, receipt, "second hint")
    assert not (e1 or e2) and "when the task starts" in text1 and "when the task starts" in text2
    await tm.wait(blocker, 5)
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "queued done"
    req = next(r for r in fake.requests if any("queued task" in (m.get("content") or "") for m in r["messages"]))
    users = [m["content"] for m in req["messages"] if m["role"] == "user"]
    assert users[0] == "queued task"
    assert users[1].startswith(CALLER_MESSAGE_MARKER) and users[1].endswith("first hint")
    assert users[2].startswith(CALLER_MESSAGE_MARKER) and users[2].endswith("second hint")
    await tm.stop()


async def test_a_message_arriving_while_the_final_answer_is_written_keeps_the_task_going(db, tmp_path):
    add_model(db, "m")
    holder = {}

    def first_call(body):
        # The caller's message arrives while the model is writing its answer.
        tm.send_message(holder["id"], "one more thing", sender="tester")
        return sse("first answer")

    fake = FakeLLM({"m": [first_call, sse("final answer with both")]})
    tm = manager(db, fake)
    await tm.start()
    holder["id"] = await submit(tm, tmp_path, "original")
    task = await tm.wait(holder["id"], 5)
    assert task["status"] == "succeeded" and task["result"] == "final answer with both"
    second = fake.requests[1]["messages"]
    assert any(m["role"] == "assistant" and (m.get("content") or "") == "first answer" for m in second)
    assert second[-1]["content"].startswith(CALLER_MESSAGE_MARKER)
    assert "one more thing" in second[-1]["content"]
    assert db.count_queued_messages(holder["id"]) == 0
    await tm.stop()


async def test_messages_reset_the_step_budget(db, tmp_path):
    """A task that reached its step limit reads an appended message instead of
    ending over its limit, and the step budget starts afresh (ADR 0123)."""
    add_model(db, "m")
    db.set_setting("max_steps_task", 1)
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "write", "arguments": {"path": str(tmp_path / "a.txt"), "content": "x"}}]),
        sse("unused"),
        sse("finished after the message"),
    ]})
    tm = manager(db, fake)
    await tm.start()
    holder = {}

    # The first tool call returns; before the wrap-up call answers, the caller
    # sends a message. The step budget restarts, so the next call may use a tool.
    def second_call(body):
        tm.send_message(holder["id"], "also write b", sender="tester")
        return sse("partial conclusion")

    fake.scripts["m"][1] = second_call
    holder["id"] = await submit(tm, tmp_path, "write a")
    task = await tm.wait(holder["id"], 5)
    assert task["status"] == "succeeded" and task["result"] == "finished after the message"
    assert task["error"] is None
    await tm.stop()


async def test_messages_reset_the_time_limit(db, tmp_path):
    """The time limit starts over when the task reads a message, both the soft
    limit of the loop and the hard backstop (ADR 0123)."""
    add_model(db, "m")
    db.set_setting("task_timeout_s", 0.25)
    holder = {}

    def second_call(body):
        tm.send_message(holder["id"], "more work", sender="tester")
        return bash_sleep(0.1)

    fake = FakeLLM({"m": [bash_sleep(0.2), second_call, sse("finished after the reset")]})
    tm = manager(db, fake)
    await tm.start()
    holder["id"] = await submit(tm, tmp_path, "work")
    task = await tm.wait(holder["id"], 5)
    assert task["status"] == "succeeded" and task["result"] == "finished after the reset"
    assert not [e for e in db.list_events(holder["id"]) if e["type"] == "over_limit"]
    await tm.stop()


async def test_a_message_arriving_during_wrap_up_lets_the_conclusion_finish_then_continues(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_steps_task", 1)
    holder = {}

    def wrap_up_call(body):
        tm.send_message(holder["id"], "then do this too", sender="tester")
        return sse("## Conclusion\npartial\n\n## Evidence\nnone")

    fake = FakeLLM({"m": [bash_sleep(0.05), wrap_up_call, sse("complete result")]})
    tm = manager(db, fake)
    await tm.start()
    holder["id"] = await submit(tm, tmp_path, "work")
    task = await tm.wait(holder["id"], 5)
    assert task["status"] == "succeeded" and task["result"] == "complete result"
    assert task["error"] is None
    # the wrap-up conclusion is in the history the continued call saw
    last = fake.requests[-1]["messages"]
    assert any("partial" in (m.get("content") or "") for m in last if m["role"] == "assistant")
    assert any(CALLER_MESSAGE_MARKER in (m.get("content") or "") for m in last if m["role"] == "user")
    await tm.stop()


async def test_cancel_drops_unread_messages_and_reports_how_many(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [bash_sleep(2), sse("never")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "go")
    await until(lambda: len(fake.requests) == 1)
    await send(tm, receipt, "one")
    await send(tm, receipt, "two")
    out, is_error = await tm.tools.call("cancel", {"ids": [receipt]})
    assert not is_error and "dropped unread messages: 2" in out
    task = await tm.wait(receipt, 5)
    assert task["status"] == "cancelled"
    assert db.count_queued_messages(receipt) == 0
    statuses = [r["status"] for r in db.all("SELECT status FROM task_messages WHERE task_id = ? ORDER BY id", (receipt,))]
    assert statuses == ["discarded", "discarded"]
    await tm.stop()


async def test_a_message_while_cancelling_is_rejected(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [bash_sleep(2), sse("never")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "go")
    await until(lambda: len(fake.requests) == 1)
    tm.cancel(receipt)
    out, is_error = await send(tm, receipt, "too late")
    assert is_error and "being cancelled" in out
    await tm.wait(receipt, 5)
    # once cancelled, a message reopens it instead
    fake.scripts["m"] = [sse("after reopening")]
    out, is_error = await send(tm, receipt, "now change direction")
    assert not is_error and "reopened" in out
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "after reopening"
    await tm.stop()


async def test_only_agent_tasks_accept_messages(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    chat_receipt = tm.send(sid, "hello")
    await tm.wait(chat_receipt, 5)
    out, is_error = await send(tm, chat_receipt, "hi")
    assert is_error and "conversation message" in out

    session = db.get_session(sid)
    db.insert_task("rcpt_compact", "", session["cwd"], "panel", sid, "compact")
    db.update_task("rcpt_compact", status="succeeded", finished_at=time.time())
    out, is_error = await send(tm, "rcpt_compact", "hi")
    assert is_error and "conversation message" in out

    out, is_error = await send(tm, "rcpt_missing", "hi")
    assert is_error and "not found" in out
    out, is_error = await send(tm, chat_receipt, "   ")
    assert is_error and "non-empty" in out
    await tm.stop()


# -- reopening ---------------------------------------------------------------

async def test_a_finished_task_is_reopened_under_the_same_receipt(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("first answer"), sse("second answer")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "original instruction")
    first = await tm.wait(receipt, 5)
    assert first["status"] == "succeeded" and first["result"] == "first answer"
    rounds_before = first["rounds"]

    out, is_error = await send(tm, receipt, "please also cover X", caller="tester")
    assert not is_error and "reopened" in out and "`wait`" in out
    reopened = tm.get(receipt)
    assert reopened["status"] in ("running", "succeeded")
    second = await tm.wait(receipt, 5)
    assert second["status"] == "succeeded" and second["result"] == "second answer"
    assert second["rounds"] == rounds_before + 1
    assert second["finished_at"] and second["error"] is None

    # full original context is in the reopened call, with the message as the
    # latest user message
    msgs = fake.requests[1]["messages"]
    assert any(m["role"] == "user" and m["content"] == "original instruction" for m in msgs)
    assert any(m["role"] == "assistant" and m["content"] == "first answer" for m in msgs)
    assert msgs[-1]["role"] == "user" and msgs[-1]["content"].startswith(CALLER_MESSAGE_MARKER)
    assert "please also cover X" in msgs[-1]["content"]

    # wait on the reopened receipt really waits for the new result
    task = await tm.wait(receipt, 0.01)
    assert task["status"] == "succeeded"
    statuses = [e["data"]["status"] for e in db.list_events(receipt) if e["type"] == "status"]
    assert statuses[-2:] == ["running", "succeeded"]
    await tm.stop()


async def test_all_four_final_states_can_be_reopened(db, tmp_path):
    # failed
    add_model(db, "m")
    fake = FakeLLM({"m": [httpx.Response(500, text="kaput"), sse("recovered from failure")]})
    tm = manager(db, fake)
    await tm.start()
    failed = await submit(tm, tmp_path, "fail")
    assert (await tm.wait(failed, 5))["status"] == "failed"
    db.execute("UPDATE models SET cooldown_until = 0")  # the failed model is usable again
    out, err = await send(tm, failed, "try again")
    assert not err and "reopened" in out
    task = await tm.wait(failed, 5)
    assert task["status"] == "succeeded" and task["result"] == "recovered from failure" and task["error"] is None

    # over_limit
    db.set_setting("max_steps_task", 1)
    db.set_setting("task_timeout_s", 30)
    fake2 = FakeLLM({"m": [bash_sleep(0.05), sse("partial conclusion"), sse("done after reopen")]})
    tm.agent.http = fake2.client()
    over = await submit(tm, tmp_path, "over")
    first = await tm.wait(over, 5)
    assert first["status"] == "over_limit"
    out, err = await send(tm, over, "continue")
    assert not err and "reopened" in out
    task = await tm.wait(over, 5)
    assert task["status"] == "succeeded" and task["result"] == "done after reopen" and task["error"] is None

    # cancelled
    db.set_setting("max_steps_task", 90)
    fake3 = FakeLLM({"m": [bash_sleep(2), sse("done after cancel reopen")]})
    tm.agent.http = fake3.client()
    cancelled = await submit(tm, tmp_path, "cancel me")
    await until(lambda: len(fake3.requests) == 1)
    tm.cancel(cancelled)
    assert (await tm.wait(cancelled, 5))["status"] == "cancelled"
    out, err = await send(tm, cancelled, "new direction")
    assert not err and "reopened" in out
    task = await tm.wait(cancelled, 5)
    assert task["status"] == "succeeded" and task["result"] == "done after cancel reopen"
    await tm.stop()


async def test_a_task_older_than_24_hours_is_not_reopened(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "old")
    await tm.wait(receipt, 5)
    db.update_task(receipt, finished_at=time.time() - REOPEN_MAX_AGE_S - 60)
    out, is_error = await send(tm, receipt, "hello?")
    assert is_error and "24 hours" in out and "submit it again" in out
    assert tm.get(receipt)["status"] == "succeeded"
    assert db.count_queued_messages(receipt) == 0
    await tm.stop()


async def test_reopening_prefers_the_last_model_and_keeps_the_stats(db, tmp_path):
    m1 = add_model(db, "m1", tier=1)
    add_model(db, "m2", tier=2)
    fake = FakeLLM({
        "m1": [httpx.Response(500, text="down")],
        "m2": [sse("from m2"), sse("again from m2")],
    })
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "switch")
    done = await tm.wait(receipt, 5)
    assert done["status"] == "succeeded" and done["result"] == "from m2"
    assert json.loads(done["models"]) == ["fake/m1", "fake/m2"]

    out, is_error = await send(tm, receipt, "continue")
    assert not is_error
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "again from m2"
    assert fake.requests[-1]["model"] == "m2"  # the model it ended on, not a fresh draw
    assert json.loads(task["models"]) == ["fake/m1", "fake/m2"]  # continued, not reset
    assert task["prompt_tokens"] >= done["prompt_tokens"]
    await tm.stop()


async def test_reopening_falls_back_when_the_last_model_is_unavailable(db, tmp_path):
    m1 = add_model(db, "m1", tier=1)
    m2 = add_model(db, "m2", tier=2)
    fake = FakeLLM({"m1": [sse("first")], "m2": [sse("fallback")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "work")
    await tm.wait(receipt, 5)
    db.execute("UPDATE models SET enabled = 0 WHERE id = ?", (m1,))
    out, is_error = await send(tm, receipt, "continue")
    assert not is_error
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "fallback"
    assert fake.requests[-1]["model"] == "m2"
    await tm.stop()


async def test_a_reopened_task_runs_without_a_concurrency_slot(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_concurrency", 1)

    def script(body):
        text = json.dumps(body["messages"], ensure_ascii=False)
        if "blocker" in text and (body["messages"][-1]["role"] == "system" or "blocker" in (body["messages"][-1].get("content") or "")):
            if any(m["role"] == "tool" for m in body["messages"]):
                return sse("blocker done")
            return bash_sleep(0.8)
        return sse("reopened ran")

    fake = FakeLLM({"m": [script]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "target")
    first = await tm.wait(receipt, 5)
    assert first["status"] == "succeeded" and first["result"] == "reopened ran"
    # A blocker holds the only concurrency slot and a third task queues behind it.
    blocker = await submit(tm, tmp_path, "blocker")
    await until(lambda: len([r for r in fake.requests if any("blocker" in (m.get("content") or "") for m in r["messages"])]) >= 1)
    queued = await submit(tm, tmp_path, "waiting task")
    assert tm.get(queued)["status"] == "queued"
    out, is_error = await send(tm, receipt, "carry on")
    assert not is_error
    reopened = await tm.wait(receipt, 5)
    assert reopened["status"] == "succeeded" and reopened["result"] == "reopened ran"
    assert tm.get(blocker)["status"] == "running"  # ran while the slot was still held
    assert tm.get(queued)["status"] == "queued"
    await tm.wait(blocker, 5)
    await tm.stop()


async def test_a_late_message_missed_at_the_end_reopens_the_task_at_once(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("first"), sse("after the late message")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "work")
    original_finish = tm._finish
    injected = {"done": False}

    def finish_with_late_message(task_id, status, *args, **kwargs):
        if task_id == receipt and status == "succeeded" and not injected["done"]:
            injected["done"] = True
            # Sent while still running but after the loop's last look.
            tm.db.add_task_message(receipt, "late message", "tester")
        return original_finish(task_id, status, *args, **kwargs)

    tm._finish = finish_with_late_message
    task = await tm.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "after the late message"
    assert injected["done"]
    assert any(CALLER_MESSAGE_MARKER in (m.get("content") or "") and "late message" in m["content"]
               for m in fake.requests[-1]["messages"] if m["role"] == "user")
    await tm.stop()


async def test_a_running_task_failed_by_a_restart_keeps_its_unread_messages(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [bash_sleep(5), sse("never")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = await submit(tm, tmp_path, "work")
    await until(lambda: len(fake.requests) == 1)
    await send(tm, receipt, "saved before restart")
    await tm.stop()
    assert db.get_task(receipt)["status"] == "failed"
    assert db.count_queued_messages(receipt) == 1  # left for a later reopen

    fake2 = FakeLLM({"m": [sse("continued after restart")]})
    tm2 = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake2.client()))
    await tm2.start()
    assert db.get_task(receipt)["status"] == "failed"  # start does not auto-reopen
    out, is_error = await send(tm2, receipt, "new message after restart")
    assert not is_error and "reopened" in out
    task = await tm2.wait(receipt, 5)
    assert task["status"] == "succeeded" and task["result"] == "continued after restart"
    users = [m["content"] for m in fake2.requests[0]["messages"] if m["role"] == "user"]
    assert any("saved before restart" in u for u in users)
    assert any("new message after restart" in u for u in users)
    assert users.index(next(u for u in users if "saved before restart" in u)) < \
        users.index(next(u for u in users if "new message after restart" in u))
    await tm2.stop()


async def test_a_turn_that_reopened_a_task_cancels_it_when_the_turn_ends(db, tmp_path):
    task_model = add_model(db, "task-model", tier=1)
    chat_model = add_model(db, "chat-model", tier=99)
    child_holder = {}

    def task_script(body):
        if not any(m["role"] == "user" and CALLER_MESSAGE_MARKER in (m.get("content") or "")
                   for m in body["messages"]):
            return sse("child first result")
        if any(m["role"] == "tool" for m in body["messages"]):
            return sse("child done")
        return bash_sleep(5)

    def chat_script(body):
        if any(m["role"] == "tool" for m in body["messages"]):
            return sse("parent done")
        return sse(tool_calls=[{"name": "mcp__mrouteagent__send_message",
                                "arguments": {"id": child_holder["id"], "message": "keep going"}}])

    fake = FakeLLM({"task-model": [task_script], "chat-model": [chat_script]})
    tm = manager(db, fake)
    await tm.start()
    child_holder["id"] = await submit(tm, tmp_path, "child")
    first = await tm.wait(child_holder["id"], 5)
    assert first["status"] == "succeeded" and first["result"] == "child first result"

    sid = tm.create_session(str(tmp_path))
    db.update_session(sid, model_id=chat_model)
    parent = tm.send(sid, "reopen the child")
    parent_task = await tm.wait(parent, 5)
    assert parent_task["status"] == "succeeded" and parent_task["result"] == "parent done"
    await until(lambda: tm.get(child_holder["id"])["status"] == "cancelled", timeout=3)
    assert tm.get(child_holder["id"])["status"] == "cancelled"
    await tm.stop()


# -- prompts and tools -------------------------------------------------------

async def test_the_task_prompt_carries_the_appended_message_rules(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    # A mode text saved before the rule existed still gets it.
    db.set_setting("mode_prompt_task", "<mode>Custom task mode.</mode>")
    from mrouteagent.agent import system_prompt
    created = tm.create_session(str(tmp_path), source="mcp")
    prompt = system_prompt(db, "task", str(tmp_path), ["read"], session_id=created)
    assert "Custom task mode." in prompt
    assert "<caller_messages>" in prompt and CALLER_MESSAGE_RULES in prompt
    assert CALLER_MESSAGE_MARKER in prompt
    assert "newest message takes precedence" in prompt
    chat = system_prompt(db, "chat", str(tmp_path), ["read"], session_id=created)
    assert "<caller_messages>" not in chat
    preview = Agent(db, Scheduler(db)).preview_task()["system_prompt"]
    assert "<caller_messages>" in preview
    await tm.stop()


def test_send_message_is_advertised_and_editable_like_the_other_task_tools(db, tmp_path):
    from starlette.testclient import TestClient
    from mrouteagent.app import State, create_app
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        meta = client.get("/api/meta").json()
        names = [t["name"] for t in meta["task_tools"]]
        assert names[-1] == "send_message"
        schemas = client.get("/api/tasks/prompt-preview").json()
        assert schemas  # the endpoint still answers
        settings = client.get("/api/settings").json()
        assert "send_message" in settings["tool_descriptions"]
        assert "reopened" in settings["tool_descriptions"]["send_message"]
        # the panel can edit the description, and it reaches the MCP listing
        r = client.put("/api/settings", json={"tool_descriptions": {"send_message": "Custom send."}})
        assert r.status_code == 200, r.text

    state2 = State(tmp_path / "data2.db")
    state2.db.set_setting("task_tool_descriptions", {"send_message": "Custom send."})
    from mrouteagent.tasktools import input_schemas, tool_descriptions
    assert tool_descriptions(state2.db)["send_message"] == "Custom send."
    schema = input_schemas(state2.db)["send_message"]
    assert schema["required"] == ["id", "message"]


def test_legacy_task_messages_table_is_migrated(tmp_path):
    """Earlier builds of ADR 0126 stored task_messages as text/caller/state."""
    import sqlite3
    from mrouteagent.db import Database

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', cwd TEXT NOT NULL,
          source TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          updated_at REAL NOT NULL);
        CREATE TABLE tasks (id TEXT PRIMARY KEY, session_id TEXT, mode TEXT NOT NULL DEFAULT 'task',
          instruction TEXT NOT NULL, cwd TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE task_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
          text TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          state TEXT NOT NULL DEFAULT 'queued');
        INSERT INTO sessions(id, title, cwd, source, created_at, updated_at)
          VALUES ('s_old', 'old', '/tmp', 'mcp', 1, 1);
        INSERT INTO tasks(id, session_id, instruction, cwd, status, created_at)
          VALUES ('rcpt_old', 's_old', 'go', '/tmp', 'succeeded', 1);
        INSERT INTO task_messages(task_id, text, caller, created_at, state)
          VALUES ('rcpt_old', 'already read', 'claude-code', 2, 'read');
        INSERT INTO task_messages(task_id, text, caller, created_at, state)
          VALUES ('rcpt_old', 'still queued', 'claude-code', 3, 'queued');
    """)
    con.commit()
    con.close()

    db = Database(path)
    cols = [r["name"] for r in db.all("PRAGMA table_info(task_messages)")]
    assert {"id", "task_id", "sender", "content", "status", "created_at", "read_at"} <= set(cols)
    rows = db.all("SELECT * FROM task_messages ORDER BY id")
    assert [(r["sender"], r["content"], r["status"]) for r in rows] == [
        ("claude-code", "already read", "read"),
        ("claude-code", "still queued", "queued")]
    assert rows[0]["read_at"] == 2 and rows[1]["read_at"] is None
    assert db.count_queued_messages("rcpt_old") == 1
    db.close()
