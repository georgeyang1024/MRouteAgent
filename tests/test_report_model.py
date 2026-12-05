"""Model continuity of a report: one tool-free call, inheriting failover."""

import json
import random

import httpx

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent
from mrouteagent.scheduler import Scheduler


async def test_one_shot_is_tool_free_and_inherits_the_task_model(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("## 结论\nok")]})
    agent = Agent(db, Scheduler(db, random.Random(0)), None, fake.client())
    db.insert_task("t1", "do it", str(tmp_path), "test")
    db.update_task("t1", models=json.dumps(["m"]))
    out = await agent.one_shot(db.get_task("t1"), lambda _t, _d: None, "write the report",
                               deadline_s=60.0)
    assert "## 结论" in out
    assert len(fake.requests) == 1
    assert "tools" not in fake.requests[0]
    session = db.get_session(db.get_task("t1")["session_id"])
    assert json.loads(session["messages"] or "[]") == []  # a report is not a turn
    assert db.get_task("t1")["models"] == json.dumps(["m"])


async def test_one_shot_keeps_the_task_failover_path(db, tmp_path):
    """A failed model cools down and the next one writes the report."""
    add_model(db, "a", tier=1)
    add_model(db, "b", tier=1)
    fake = FakeLLM({"a": [httpx.ConnectError("down")], "b": [sse("## 结论\nfrom b")]})
    agent = Agent(db, Scheduler(db, random.Random(0)), None, fake.client())
    db.insert_task("t1", "do it", str(tmp_path), "test")
    out = await agent.one_shot(db.get_task("t1"), lambda _t, _d: None, "write the report",
                               start_label="fake/a", deadline_s=60.0)
    assert "from b" in out
    used = [request["model"] for request in fake.requests]
    assert used[0] == "a" and used[-1] == "b"  # the inherited retry ladder may revisit a
    assert db.one("SELECT cooldown_until FROM models WHERE model = ?", ("a",))["cooldown_until"] > 0
