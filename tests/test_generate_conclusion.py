"""Tests for generate_conclusion at the task-tool seam (ADR 0101, 0103).

The conclusion tool only generates content for AgentTasks that ended without a
usable result; it never stops a task, never changes its status or error, and
never overwrites a conclusion already there.
"""

import asyncio
import json

from mrouteagent.agent import OverLimit, TaskFailed
from mrouteagent.tasks import TaskManager

CONCLUSION = "## 结论\n已查明\n\n## 证据\npath:12\n\n## 未完成部分\n收尾"


class ReportingAgent:
    def __init__(self, conclusion=CONCLUSION, fail=False):
        self.conclusion = conclusion
        self.fail = fail
        self.gate = None
        self.manager = None
        self.prompts = []
        self.calls = []

    def log_timeout_delivery(self, task_id, ran_s=None):
        pass

    async def run(self, task, emit, **_kw):
        if task["instruction"].startswith("hang"):
            emit("delta", {"kind": "content", "text": "a half-written sentence"})
            await asyncio.Event().wait()
        if task["instruction"].startswith("done"):
            return "the original result"
        if task["instruction"].startswith("concluded"):
            raise OverLimit("what it found so far", "Reached the limit of 3 steps.")
        if task["instruction"].startswith("over"):
            raise OverLimit("", "Reached the limit of 3 steps. The model did not write a conclusion.")
        raise TaskFailed("it broke")

    async def one_shot(self, task, emit, prompt, **kwargs):
        self.prompts.append(prompt)
        self.calls.append(kwargs)
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise TaskFailed("all models failed")
        return self.conclusion


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def submit(db, tmp_path, agent, prompt="fail a"):
    tm = TaskManager(db, agent)
    await tm.start()
    text, is_error = await tm.tools.call(
        "submit_tasks", {"tasks": [{"prompt": prompt}], "cwd": str(tmp_path)})
    assert not is_error, text
    (receipt,) = json.loads(next(l for l in text.splitlines() if l.startswith("ids: "))[5:])
    return tm, receipt


async def test_failed_task_gets_a_conclusion_without_changing_status(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert not is_error, out
    assert CONCLUSION in out
    row = db.get_task(receipt)
    assert row["status"] == "failed" and row["error"] == "it broke"
    assert row["result"] == CONCLUSION
    assert len(agent.prompts) == 1
    await tm.stop()


async def test_a_running_task_is_rejected_and_not_cancelled(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent, "hang a")
    await until(lambda: db.get_task(receipt)["status"] == "running")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert is_error and "call `cancel` first" in out
    assert db.get_task(receipt)["status"] == "running"
    assert agent.prompts == []
    await tm.stop()


async def test_a_succeeded_task_keeps_its_result(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent, "done a")
    await until(lambda: db.get_task(receipt)["status"] == "succeeded")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert is_error and "already has a result" in out
    assert db.get_task(receipt)["result"] == "the original result"
    assert agent.prompts == []
    await tm.stop()


async def test_an_over_limit_task_without_a_conclusion_gets_one(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent, "over a")
    await until(lambda: db.get_task(receipt)["status"] == "over_limit")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert not is_error, out
    assert "status: over_limit" in out and CONCLUSION in out
    row = db.get_task(receipt)
    assert row["status"] == "over_limit" and row["result"] == CONCLUSION
    assert row["error"] == "Reached the limit of 3 steps. The model did not write a conclusion."
    assert "status: over_limit" in agent.prompts[0]
    await tm.stop()


async def test_an_over_limit_conclusion_is_not_replaced(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent, "concluded a")
    await until(lambda: db.get_task(receipt)["status"] == "over_limit")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert is_error and "already has a result" in out
    assert db.get_task(receipt)["result"] == "what it found so far"
    assert agent.prompts == []
    await tm.stop()


async def test_failed_generation_is_not_stored_and_can_be_retried(db, tmp_path):
    agent = ReportingAgent(fail=True)
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    assert not is_error and "生成结论失败：all models failed" in out
    assert db.get_task(receipt)["result"] in (None, "")
    assert len(agent.prompts) == 1

    agent.fail = False
    out, _ = await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    assert CONCLUSION in out and db.get_task(receipt)["result"] == CONCLUSION
    assert len(agent.prompts) == 2
    await tm.stop()


async def test_existing_conclusion_is_returned_without_another_call(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    first, _ = await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    second, _ = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert first == second and CONCLUSION in second
    assert len(agent.prompts) == 1
    await tm.stop()


async def test_concurrent_calls_share_one_generation(db, tmp_path):
    agent = ReportingAgent()
    agent.gate = asyncio.Event()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    first_task = asyncio.create_task(tm.tools.call("generate_conclusion", {"ids": [receipt]}))
    await until(lambda: len(agent.prompts) == 1)
    second_task = asyncio.create_task(tm.tools.call("generate_conclusion", {"ids": [receipt]}))
    await asyncio.sleep(0)
    agent.gate.set()
    first, second = await asyncio.gather(first_task, second_task)

    assert CONCLUSION in first[0] and first[0] == second[0]
    assert len(agent.prompts) == 1
    await tm.stop()


async def test_queued_caller_times_out_with_a_message(db, tmp_path):
    db.set_setting("command_timeout_s", 0.1)
    agent = ReportingAgent()
    agent.gate = asyncio.Event()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    first = asyncio.create_task(tm.tools.call("generate_conclusion", {"ids": [receipt]}))
    await until(lambda: len(agent.prompts) == 1)
    out, is_error = await tm.tools.call("generate_conclusion", {"ids": [receipt]})

    assert not is_error and "结论仍在生成中" in out
    assert db.get_task(receipt)["result"] in (None, "")
    agent.gate.set()
    await first
    await tm.stop()


async def test_generation_deadline_follows_the_tool_duration_settings(db, tmp_path):
    """The total time one generation may take is the default command timeout,
    capped by the max command timeout — not a hardcoded 60 seconds."""
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    assert agent.calls[0]["deadline_s"] == 120.0

    db.update_task(receipt, result=None)
    db.set_setting("command_timeout_s", 90)
    db.set_setting("command_timeout_max_s", 600)
    await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    assert agent.calls[1]["deadline_s"] == 90.0

    db.update_task(receipt, result=None)
    db.set_setting("command_timeout_s", 900)
    db.set_setting("command_timeout_max_s", 600)
    await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    assert agent.calls[2]["deadline_s"] == 600.0
    await tm.stop()


async def test_snapshot_carries_the_failure_reason(db, tmp_path):
    agent = ReportingAgent()
    tm, receipt = await submit(db, tmp_path, agent)
    await until(lambda: db.get_task(receipt)["status"] == "failed")

    await tm.tools.call("generate_conclusion", {"ids": [receipt]})
    prompt = agent.prompts[0]

    assert "error: it broke" in prompt
    assert "An AgentTask has ended" in prompt
    assert "was interrupted" not in prompt
    assert all(section in prompt for section in ("## 结论", "## 证据", "## 未完成部分"))
    await tm.stop()


def test_panel_lists_tasks_by_their_stored_status(tmp_path):
    """A generated conclusion has no status of its own (ADR 0103): the panel
    shows and filters the stored status, and shows it as the task's result."""
    from starlette.testclient import TestClient
    from mrouteagent.app import State, create_app

    state = State(tmp_path / "data.db")
    state.db.insert_session("s_probe", "/tmp", "mcp", "probe")
    for receipt, instruction in (
        ("rcpt_cancel", "cancelled with a generated conclusion"),
        ("rcpt_over", "over the limit, concluded"),
        ("rcpt_plain", "plain cancel"),
        ("rcpt_bare", "over the limit, no conclusion"),
        ("rcpt_done", "done"),
    ):
        state.db.insert_task(receipt, instruction, "/tmp", "probe", session_id="s_probe")
    state.db.update_task("rcpt_cancel", status="cancelled", result=CONCLUSION)
    state.db.update_task("rcpt_over", status="over_limit", error="Reached the limit of 3 steps.", result="partial")
    state.db.update_task("rcpt_plain", status="cancelled")
    state.db.update_task("rcpt_bare", status="over_limit", error="Reached the time limit of 9 seconds.")
    state.db.update_task("rcpt_done", status="succeeded", result="fine")

    with TestClient(create_app(state)) as client:
        listing = client.get("/api/tasks").json()
        by_id = {r["id"]: r for r in listing["items"]}
        assert {r: by_id[r]["status"] for r in by_id} == {
            "rcpt_cancel": "cancelled", "rcpt_over": "over_limit", "rcpt_plain": "cancelled",
            "rcpt_bare": "over_limit", "rcpt_done": "succeeded"}
        assert all("report_status" not in r and "display_status" not in r for r in listing["items"])
        assert listing["counts"] == {"cancelled": 2, "over_limit": 2, "succeeded": 1}
        assert {r["id"] for r in client.get("/api/tasks?status=over_limit").json()["items"]} == {
            "rcpt_over", "rcpt_bare"}
        assert {r["id"] for r in client.get("/api/tasks?status=cancelled").json()["items"]} == {
            "rcpt_cancel", "rcpt_plain"}
        assert client.get("/api/tasks?status=reported").json()["items"] == []

        detail = client.get("/api/tasks/rcpt_cancel").json()
        assert detail["status"] == "cancelled" and detail["result"] == CONCLUSION
        turns = {t["id"]: t for t in client.get("/api/sessions/s_probe/turns").json()["items"]}
        assert turns["rcpt_over"]["status"] == "over_limit" and turns["rcpt_over"]["result"] == "partial"
        assert turns["rcpt_cancel"]["status"] == "cancelled" and turns["rcpt_cancel"]["result"] == CONCLUSION
        session = client.get("/api/sessions/s_probe").json()
        assert [t["status"] for t in session["tasks"]][:2] == ["cancelled", "over_limit"]


def test_old_timeouts_are_read_as_over_limit(tmp_path):
    from mrouteagent.db import Database

    db = Database(tmp_path / "old.db")
    db.insert_task("rcpt_old", "slow", "/tmp", "probe")
    db.update_task("rcpt_old", status="timeout", error="The task exceeded the time limit of 9 seconds.")
    db.close()
    db = Database(tmp_path / "old.db")
    row = db.get_task("rcpt_old")
    assert row["status"] == "over_limit" and "time limit" in row["error"]
    db.close()
