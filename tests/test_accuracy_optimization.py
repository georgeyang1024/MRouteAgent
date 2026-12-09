"""Tests for ADR 0116: tiered cooldown, per-model timeouts, loop detection, edit/stale-read,
full-timeline conclusion snapshot, and CJK/joint memory search."""

from __future__ import annotations

import json
import time
import httpx
import pytest
from fastapi.testclient import TestClient

from mrouteagent import llm
from mrouteagent.agent import Agent, LoopDetector
from mrouteagent.app import State, create_app
from mrouteagent.memory import Memory, expand_query_words, memory_tools
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager
from mrouteagent.tools.base import ToolContext, ToolError
from mrouteagent.tools import fs as fs_tools


def _add_model(db, name: str, tier: int = 1, **extra) -> int:
    pid = db.one("SELECT id FROM providers LIMIT 1")
    pid = pid["id"] if pid else db.execute(
        "INSERT INTO providers(name, base_url, api_key, enabled) VALUES('fake', 'http://fake/v1', 'k', 1)"
    ).lastrowid
    return db.execute(
        "INSERT INTO models(provider_id, model, tier, context_window, first_token_timeout_s, idle_timeout_s, enabled) "
        "VALUES(?, ?, ?, 128000, ?, ?, 1)",
        (pid, name, tier, extra.get("first_token_timeout_s"), extra.get("idle_timeout_s")),
    ).lastrowid


def test_tiered_cooldown_backoff_retry_after_and_reset(db):
    sched = Scheduler(db)
    db.set_setting("cooldown_s", 3600)
    m400 = _add_model(db, "m400")
    m429 = _add_model(db, "m429")
    m500 = _add_model(db, "m500")
    m401 = _add_model(db, "m401")

    assert sched.mark_failed(m400, "bad req", status=400) == 0.0
    assert db.get_model(m400)["cooldown_until"] == 0

    now = time.time()
    u1 = sched.mark_failed(m429, "rate", status=429)
    u2 = sched.mark_failed(m429, "rate", status=429)
    assert 25 <= u1 - now <= 35 and 55 <= u2 - now <= 65

    u_ra = sched.mark_failed(m429, "rate", status=429, retry_after=90)
    assert 85 <= u_ra - now <= 95

    sched.record_success(m429)
    u_reset = sched.mark_failed(m429, "rate", status=429)
    assert 25 <= u_reset - now <= 35

    u500_1 = sched.mark_failed(m500, "err", status=500)
    u500_2 = sched.mark_failed(m500, "err", status=500)
    assert 55 <= u500_1 - now <= 65 and 115 <= u500_2 - now <= 125

    u401 = sched.mark_failed(m401, "auth", status=401)
    assert u401 - now > 3500


def test_model_timeout_overrides_api_and_helper(tmp_path):
    state = State(tmp_path / "data.db")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state)) as client:
        pid = client.post("/api/providers", headers=headers, json={
            "name": "p", "base_url": "http://x/v1", "api_key": "k",
        }).json()["id"]
        mid = client.post("/api/models", headers=headers, json={
            "provider_id": pid, "model": "slow-r1", "tier": 1, "context_window": 128000,
            "first_token_timeout_s": 180, "idle_timeout_s": 45,
        }).json()["id"]
        assert client.post("/api/models", headers=headers, json={
            "provider_id": pid, "model": "bad", "tier": 1, "context_window": 128000,
            "first_token_timeout_s": 0,
        }).status_code == 400
        model = state.db.get_model(mid)
        defaults = {
            "first_token_timeout_s": state.db.get_setting("first_token_timeout_s"),
            "idle_timeout_s": state.db.get_setting("idle_timeout_s"),
        }
        assert llm.model_timeouts(model, defaults) == (180.0, 45.0)
        assert llm.model_timeouts({"first_token_timeout_s": None, "idle_timeout_s": None},
                                  {"first_token_timeout_s": 60, "idle_timeout_s": 20}) == (60.0, 20.0)
    state.db.close()


def test_loop_detector_flags_repeats_and_error_streaks_but_ignores_polling():
    ld = LoopDetector()
    # Polling tools do not trigger exact-repeat warnings.
    for _ in range(5):
        assert ld.record([("bash_output", '{"id":"bg_1"}', False)]) is None

    assert ld.record([("read", '{"path":"a.py"}', False)]) is None
    assert ld.record([("read", '{"path": "a.py"}', False)]) is None
    warn = ld.record([("read", '{"path":"a.py"}', False)])
    assert warn == {"kind": "exact_repeat", "tool": "read", "count": 3}

    for i in range(3):
        assert ld.record([("edit", f'{{"n":{i}}}', True)]) is None
    warn2 = ld.record([("edit", '{"n":3}', True)])
    assert warn2 == {"kind": "error_streak", "tool": "edit", "count": 4}
    # Capped at max_warnings (2) per turn.
    for _ in range(4):
        assert ld.record([("read", '{"path":"b.py"}', False)]) is None


@pytest.mark.asyncio
async def test_edit_closest_match_diff_and_stale_read_guard(tmp_path):
    f = tmp_path / "demo.py"
    f.write_text("def greet(name):\n    return f'hello {name}'\n", encoding="utf-8")
    ctx = ToolContext(cwd=str(tmp_path), settings={})

    await fs_tools.read({"path": "demo.py"}, ctx)

    # Missed edit includes closest matching snippet & line numbers.
    with pytest.raises(ToolError) as exc:
        await fs_tools.edit({"path": "demo.py", "edits": [
            {"oldText": "def greet(user):\n    return f'hello {user}'", "newText": "pass"}
        ]}, ctx)
    assert "Closest match" in str(exc.value) and "1\tdef greet(name):" in str(exc.value)

    # Successful edit succeeds and updates stored hash without bloating output with diff echo.
    out = await fs_tools.edit({"path": "demo.py", "edits": [
        {"oldText": "hello {name}", "newText": "hi {name}"}
    ]}, ctx)
    assert "Successfully replaced 1 block(s)" in out and "```diff" not in out

    # External disk change after read/edit blocks stale overwrite.
    f.write_text("def greet(name):\n    return 'external change'\n", encoding="utf-8")
    with pytest.raises(ToolError, match="modified on disk"):
        await fs_tools.edit({"path": "demo.py", "edits": [
            {"oldText": "external change", "newText": "mine"}
        ]}, ctx)
    with pytest.raises(ToolError, match="modified on disk"):
        await fs_tools.write({"path": "demo.py", "content": "overwrite"}, ctx)

    # Re-reading refreshes fingerprint and allows editing again.
    await fs_tools.read({"path": "demo.py"}, ctx)
    await fs_tools.edit({"path": "demo.py", "edits": [
        {"oldText": "external change", "newText": "updated"}
    ]}, ctx)
    assert "updated" in f.read_text(encoding="utf-8")


def test_full_timeline_conclusion_snapshot(db):
    agent = Agent(db, Scheduler(db))
    mgr = TaskManager(db, agent)
    task = {"id": "rcpt_1", "instruction": "Refactor auth", "status": "cancelled",
            "started_at": time.time() - 10, "rounds": 3, "tool_calls": 3, "error": ""}
    events = [
        {"type": "llm_call", "data": {
            "content": "Inspecting login flow",
            "tool_calls": [{"id": "c1", "name": "edit", "arguments": json.dumps({"path": "auth.py"})}],
        }},
        {"type": "tool_result", "data": {"id": "c1", "output": "ok", "is_error": False}},
        {"type": "llm_call", "data": {
            "content": "Running tests",
            "tool_calls": [{"id": "c2", "name": "bash", "arguments": json.dumps({"command": "pytest"})}],
        }},
        {"type": "tool_result", "data": {"id": "c2", "output": "2 passed", "is_error": False}},
    ]
    snap = mgr._conclusion_snapshot(task, events)
    assert "<modified_files>" in snap and "auth.py" in snap
    assert "<timeline_summary>" in snap and "step 1:" in snap and "edit(auth.py)->ok" in snap
    assert "<last_model_call>" in snap and "Running tests" in snap


@pytest.mark.asyncio
async def test_memory_cjk_expansion_and_joint_folder_recall(tmp_path):
    words = expand_query_words("用户部署架构偏好")
    assert "用户部署架构偏好" in words and any(w in words for w in ("部署架", "部署", "架构"))
    assert expand_query_words("AI") == ["AI"]

    mem = Memory(tmp_path / "memories.db")
    try:
        mem.create("服务部署偏好使用 Docker Compose 与反向代理", "部署 架构 偏好", folder_name=None)
        mem.create("该项目后端采用 FastAPI 架构与 SQLite", "架构 FastAPI", folder_name="MRouteAgent")
        mem.create("其他项目的无关记录", "架构", folder_name="OtherRepo")

        # Panel default (include_general=False) stays strict to folder.
        total_strict, items_strict = mem.search("部署架构", folder_name="MRouteAgent")
        assert total_strict == 1 and items_strict[0]["folder_name"] == "MRouteAgent"

        # Joint recall returns both project + general entries, ranking project ahead of general.
        total_joint, items_joint = mem.search("架构", folder_name="MRouteAgent", include_general=True)
        assert total_joint == 2
        assert items_joint[0]["folder_name"] == "MRouteAgent"
        assert items_joint[1]["folder_name"] is None

        # LLM memory_search tool uses joint recall by default, and respects strict_folder=True.
        search_tool = next(t for t in memory_tools(mem) if t.name == "memory_search")
        ctx = ToolContext(cwd=str(tmp_path), settings={})
        joint_text = await search_tool.handler({"query": "用户部署架构偏好", "folder_name": "MRouteAgent"}, ctx)
        assert "(general)" in joint_text and "MRouteAgent" in joint_text and "OtherRepo" not in joint_text

        strict_text = await search_tool.handler(
            {"query": "架构", "folder_name": "MRouteAgent", "strict_folder": True}, ctx
        )
        assert "MRouteAgent" in strict_text and "(general)" not in strict_text
    finally:
        mem.close()
