"""dx ADR 0148: grep tool gating, internal flag, task-mode override, session-says,
turn env vars, internal filtering and the switch-agent stale assertions."""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents, shared, skills
from mrouteagent.agent import Agent, model_label
from mrouteagent.app import State, create_app
from mrouteagent.cli import main as cli_main
from mrouteagent.scheduler import Scheduler
from mrouteagent.tools import shell
from mrouteagent.tools.base import ToolContext


@pytest.fixture
def agent_roots(tmp_path, monkeypatch):
    root = tmp_path / "system" / "agents"
    root.mkdir(parents=True)
    skills_root = tmp_path / "system" / "skills"
    skills_root.mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(root))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(skills_root))
    return root


def write_agent(root, name, text="description: 测试\n"):
    (root / f"{name}.yaml").write_text(text, encoding="utf-8")


def test_internal_key_and_list_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(tmp_path / "agents"))
    root = Path(agents.system_agents_dir())
    root.mkdir(parents=True, exist_ok=True)
    (root / "helper.yaml").write_text("description: 辅助\ninternal: true\n", encoding="utf-8")
    (root / "bad.yaml").write_text("description: 错类型\ninternal: 1\n", encoding="utf-8")
    items = {a["name"]: a for a in agents.list_agents(system_dir=str(root))}
    assert items["helper"]["internal"] is True and items["helper"]["ok"] is True
    assert items["bad"]["ok"] is False and any("internal" in e for e in items["bad"]["errors"])
    assert agents.MAX_AGENTS == 100


def test_grep_tool_only_by_literal_allow(tmp_path):
    s = State(tmp_path / "data.db")
    agent = Agent(s.db, s.scheduler, s.downstream, s.http, s.project_mcp)
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    meta = {"tools_allow": ["grep"], "tools_deny": []}
    assembled = {"keys": {"tools_allow": ["grep"], "tools_deny": []},
                 "tools_allow": ["grep"], "tools_deny": [],
                 "switches": {}, "prompt": "", "mcp": []}
    ctx = ToolContext(cwd=str(tmp_path), settings={}, db=s.db)
    handlers, _ = agent.toolset({"id": sid, "cwd": str(tmp_path), "source": "chat", "options": "{}"},
                                {}, ctx, assembled=assembled)
    assert "grep" in handlers
    (tmp_path / "a.txt").write_text("hello world\n", encoding="utf-8")
    import asyncio
    emitted = []
    call = {"id": "c1", "function": {"name": "grep", "arguments": json.dumps({"pattern": "hello"})}}
    text, _images = asyncio.run(agent._run_call(call, handlers, lambda t, d: emitted.append((t, d))))
    assert "a.txt:1:hello world" in text
    assert emitted and emitted[-1][0] == "tool_result" and emitted[-1][1]["is_error"] is False
    # wildcard does not qualify
    assembled_wild = {"keys": {"tools_allow": ["*"], "tools_deny": []},
                      "tools_allow": ["*"], "tools_deny": [],
                      "switches": {}, "prompt": "", "mcp": []}
    handlers2, _ = agent.toolset({"id": sid, "cwd": str(tmp_path), "source": "chat", "options": "{}"},
                                 {}, ctx, assembled=assembled_wild)
    assert "grep" not in handlers2
    s.db.close()


async def test_grep_real_turn_through_run_call_and_prompt_snapshot(db, tmp_path, monkeypatch, agent_roots):
    add_model(db, "m")
    write_agent(agent_roots, "grepper", "description: grep agent\ntools_allow: [grep]\n")
    (tmp_path / "a.txt").write_text("hello world\n", encoding="utf-8")
    fake = FakeLLM({"m": [sse("", tool_calls=[{"name": "grep", "arguments": {"pattern": "hello"}}]),
                          sse("done")]})
    agent = Agent(db, Scheduler(db, random.Random(0)), None, fake.client())
    task = session_task(db, tmp_path, source="chat", mode="chat", agent_name="grepper")
    events = []
    assert await agent.run(task, lambda t, d: events.append((t, d))) == "done"
    tool_results = [d for t, d in events if t == "tool_result"]
    assert tool_results and tool_results[0]["is_error"] is False
    assert "a.txt:1:hello world" in tool_results[0]["output"]
    prompt = fake.requests[0]["messages"][0]["content"]
    assert prompt.count("Use the grep tool to search file contents.") == 1
    assert "There is no content-search tool" not in prompt
    # The stored snapshot keeps the original wording; grep is render-time only.
    snap = db.get_prompt_snapshot("s1")
    assert snap is not None
    version = db.get_system_prompt(snap["prompt_id"])["content"]
    assert "Use the grep tool" not in version
    assert "There is no content-search tool" in version


def test_session_says_sources_and_exclusions(tmp_path, capsys):
    from mrouteagent.db import Database
    d = Database(tmp_path / "data.db")
    cwd = str(tmp_path)

    def add_session(sid, source="chat", caller="", ext_source=""):
        d.insert_session(sid, cwd, source, sid, caller=caller, options="{}")
        if ext_source:
            d.update_session(sid, ext_source=ext_source)

    def add_task(tid, sid, text, caller="panel", meta=None, mode="chat"):
        d.insert_task(tid, text, cwd, caller, sid, mode, meta=meta or {})

    add_session("s_panel", caller="panel")
    add_task("t1", "s_panel", "面板消息", caller="panel", meta={"via": "panel"})
    add_task("t2", "s_panel", "接口消息", caller="panel")
    add_task("t3", "s_panel", "TUI消息", caller="tui")
    add_session("s_asst", caller="assistant")
    add_task("t4", "s_asst", "值守页面消息", caller="panel", meta={"trigger": "input_task"})
    add_task("t5", "s_asst", "值守webhook", caller="assistant", meta={"trigger": "input_task"})
    add_task("t6", "s_asst", "值守巡检", caller="panel", meta={"trigger": "idle_inspection"})
    add_session("s_int", caller="integration:dingtalk", ext_source="dingtalk")
    add_task("t7", "s_int", "接入消息", caller="integration:dingtalk")
    add_task("t8", "s_panel", "定时任务消息", caller="schedule")
    add_task("t9", "s_panel", "回送消息", caller="delivery")
    add_task("t10", "s_panel", "压缩轮", caller="panel", mode="compact")
    add_session("s_task", source="mcp", caller="")
    add_task("t11", "s_task", "任务书", caller="", mode="task")
    d.close()
    cli_main(["session-says", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    lines = {}
    for line in out.splitlines():
        source, rest = line.split("\t", 1)
        text = rest.split("\t", 1)[1]
        lines[text] = source
    assert lines["面板消息"] == "panel"
    assert lines["接口消息"] == "api"
    assert lines["TUI消息"] == "tui"
    assert lines["值守页面消息"] == "sentinel_page"
    assert lines["接入消息"] == "integration:dingtalk"
    for excluded in ("值守webhook", "值守巡检", "定时任务消息", "回送消息", "压缩轮", "任务书"):
        assert excluded not in lines


def test_session_says_read_only(tmp_path, capsys):
    import asyncio

    async def seed():
        s = State(tmp_path / "data.db")
        sid = s.tasks.create_session(str(tmp_path), source="chat")
        s.tasks.send(sid, "面板说的话", caller="panel", meta={"via": "panel"})
        await asyncio.sleep(0.35)
        s.tasks.hold(sid, "定时说的话", caller="assistant")
        await asyncio.sleep(0.35)
        s.tasks.send(sid, "TUI 说的话", caller="tui")
        await asyncio.sleep(0.35)
        await s.stop()

    asyncio.run(seed())
    cli_main(["session-says", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "panel\t" in out and "面板说的话" in out
    assert "tui\t" in out and "TUI 说的话" in out
    assert "定时说的话" not in out


# -- 一轮的环境变量（票 07 契约缺口 ①–④） ------------------------------------------

TOOL = "powershell" if shell.IS_WINDOWS else "bash"


def turn_scripts(command="echo hi", model="m"):
    return {model: [sse("", tool_calls=[{"name": TOOL, "arguments": {"command": command}}]),
                    sse("done")]}


def env_runner(db, monkeypatch, scripts=None):
    """A real Agent.run whose shell call is captured instead of spawned."""
    seen = []
    holder = {}

    async def fake_run(argv, cwd, timeout, by_default=False, ctx=None):
        seen.append((ctx, dict(ctx.env)))
        hook = holder.get("on_tool")
        if hook:
            hook(len(seen))
        return "ok"

    monkeypatch.setattr(shell, "_run", fake_run)
    fake = FakeLLM(scripts if scripts is not None else turn_scripts())
    agent = Agent(db, Scheduler(db, random.Random(0)), None, fake.client())
    holder["agent"] = agent
    return agent, seen, holder


def session_task(db, tmp_path, *, sid="s1", tid="t1", source="chat", mode="chat",
                 agent_name="", caller="panel", ext_source="", team_id="", meta=None):
    db.insert_session(sid, str(tmp_path), source, "对话", caller=caller, agent=agent_name)
    fields = {}
    if ext_source:
        fields["ext_source"] = ext_source
    if team_id:
        fields["team_id"] = team_id
    if fields:
        db.update_session(sid, **fields)
    db.insert_task(tid, "hi", str(tmp_path), caller or "panel", sid, mode, meta=meta)
    return db.get_task(tid)


async def run_turn(agent, task):
    return await agent.run(task, lambda t, d: None)


async def test_turn_env_values_for_chat_with_agent(db, tmp_path, monkeypatch, agent_roots):
    add_model(db, "m")
    write_agent(agent_roots, "reviewer", "description: 评审\n")
    agent, seen, _ = env_runner(db, monkeypatch)
    task = session_task(db, tmp_path, agent_name="reviewer")
    assert await run_turn(agent, task) == "done"
    assert len(seen) == 1
    env = seen[0][1]
    assert env["MROUTEAGENT_SESSION_ID"] == "s1"
    assert env["MROUTEAGENT_TASK_ID"] == "t1"
    assert env["MROUTEAGENT_AGENT"] == "reviewer"
    assert env["MROUTEAGENT_MODEL"] == "fake/m"
    assert env["MROUTEAGENT_SLOT"] == "chat"
    assert env["MROUTEAGENT_DATA_DIR"] == str(tmp_path)
    assert env["MROUTEAGENT_SHARED_DIR"] == str(shared.shared_dir(db, "s1"))
    assert shared.shared_dir(db, "s1").is_dir()


@pytest.mark.parametrize("case", ["chat", "task", "integration", "assistant", "team"])
async def test_turn_env_slot_and_shared_dir_by_position(db, tmp_path, monkeypatch, agent_roots, case):
    add_model(db, "m")
    agent, seen, _ = env_runner(db, monkeypatch)
    kwargs = {}
    if case == "chat":
        kwargs = {"source": "chat", "mode": "chat", "caller": "panel"}
        want_slot = "chat"
    elif case == "task":
        kwargs = {"source": "panel", "mode": "task", "caller": "panel"}
        want_slot = "task"
    elif case == "integration":
        kwargs = {"source": "chat", "mode": "chat", "caller": "integration:dingtalk",
                  "ext_source": "dingtalk"}
        want_slot = "integration"
    elif case == "assistant":
        kwargs = {"source": "chat", "mode": "chat", "caller": "assistant"}
        want_slot = "assistant"
    else:  # team member session is a top-level chat turn and gets SHARED_DIR too
        kwargs = {"source": "chat", "mode": "chat", "caller": "panel", "team_id": "g1"}
        want_slot = "chat"
    task = session_task(db, tmp_path, **kwargs)
    assert await run_turn(agent, task) == "done"
    env = seen[0][1]
    assert env["MROUTEAGENT_SLOT"] == want_slot
    assert env["MROUTEAGENT_AGENT"] == ""  # General agent is the empty string
    assert env["MROUTEAGENT_SHARED_DIR"] == str(shared.shared_dir(db, "s1"))


async def test_turn_env_agent_is_empty_on_task_turns(db, tmp_path, monkeypatch, agent_roots):
    add_model(db, "m")
    write_agent(agent_roots, "reviewer", "description: 评审\n")
    agent, seen, _ = env_runner(db, monkeypatch)
    # An AgentTask always runs under the General agent even if an old row names one.
    task = session_task(db, tmp_path, source="panel", mode="task", agent_name="reviewer")
    assert await run_turn(agent, task) == "done"
    assert seen[0][1]["MROUTEAGENT_AGENT"] == ""
    assert seen[0][1]["MROUTEAGENT_SLOT"] == "task"


@pytest.mark.parametrize("case", ["meta_parent", "subtask_source"])
async def test_turn_env_no_shared_dir_for_subtasks(db, tmp_path, monkeypatch, agent_roots, case):
    add_model(db, "m")
    monkeypatch.setenv("MROUTEAGENT_SHARED_DIR", "C:/inherited/shared")
    agent, seen, _ = env_runner(db, monkeypatch)
    if case == "meta_parent":
        task = session_task(db, tmp_path, source="mcp", mode="task", caller="",
                            meta={"parent_task_id": "rcpt_parent"})
    else:
        task = session_task(db, tmp_path, source="subtask", mode="task", caller="")
    assert await run_turn(agent, task) == "done"
    env = seen[0][1]
    assert "MROUTEAGENT_SHARED_DIR" not in env
    # The parent process's inherited value does not leak into the child env either.
    child = shell.child_env(seen[0][0])
    assert "MROUTEAGENT_SHARED_DIR" not in child


async def test_turn_env_model_follows_a_switch_mid_turn(db, tmp_path, monkeypatch, agent_roots):
    first = add_model(db, "a")
    second = add_model(db, "b")
    write_agent(agent_roots, "reviewer", "description: 评审\n")
    scripts = {
        "a": [sse("", tool_calls=[{"name": TOOL, "arguments": {"command": "one"}}])],
        "b": [sse("", tool_calls=[{"name": TOOL, "arguments": {"command": "two"}}]), sse("done")],
    }
    agent, seen, holder = env_runner(db, monkeypatch, scripts)
    task = session_task(db, tmp_path, agent_name="reviewer")
    db.update_session("s1", model_id=first, auto_order=None)
    holder["on_tool"] = lambda n: agent.request_model_switch("t1", second) if n == 1 else None
    assert await run_turn(agent, task) == "done"
    assert len(seen) == 2
    assert seen[0][1]["MROUTEAGENT_MODEL"] == model_label(db.get_model(first))
    assert seen[1][1]["MROUTEAGENT_MODEL"] == model_label(db.get_model(second))


def test_shell_child_env_overrides_parent_and_appends_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "C:/only")
    monkeypatch.setenv("MROUTEAGENT_AGENT", "from-parent")
    monkeypatch.setenv("MROUTEAGENT_MODEL", "parent/model")
    monkeypatch.setenv("MROUTEAGENT_SHARED_DIR", "C:/inherited/shared")
    monkeypatch.setenv("MROUTEAGENT_SESSION_ID", "parent-session")
    monkeypatch.setattr(shell.shutil, "which", lambda name: None)
    ctx = ToolContext(cwd=str(tmp_path), settings={}, env={
        "MROUTEAGENT_SESSION_ID": "s1",
        "MROUTEAGENT_AGENT": "",
        "MROUTEAGENT_MODEL": "fake/m",
        "MROUTEAGENT_SHARED_DIR": str(tmp_path / "shared"),
    })
    env = shell.child_env(ctx)
    assert env["MROUTEAGENT_AGENT"] == ""  # empty string still wins over the parent
    assert env["MROUTEAGENT_MODEL"] == "fake/m"
    assert env["MROUTEAGENT_SESSION_ID"] == "s1"
    assert env["MROUTEAGENT_SHARED_DIR"] == str(tmp_path / "shared")
    expected_dir = str(Path(shell.__file__).resolve().parents[1].parent)
    assert env["PATH"].split(os.pathsep)[-1] == expected_dir
    # A turn without a shared dir (a subtask) drops the inherited one.
    env2 = shell.child_env(ToolContext(cwd=str(tmp_path), settings={},
                                       env={"MROUTEAGENT_AGENT": "child"}))
    assert "MROUTEAGENT_SHARED_DIR" not in env2
    assert env2["MROUTEAGENT_AGENT"] == "child"


# -- session-says：团队面板消息的 via 透传 -----------------------------------------

def test_session_says_team_panel_message(tmp_path, capsys):
    async def seed():
        s = State(tmp_path / "data.db")
        gid = s.tasks.create_session(str(tmp_path), source="team", title="群")
        mid = s.tasks.create_session(str(tmp_path), source="chat", title="通用")
        s.db.update_session(mid, team_id=gid, agent="")
        s.tasks.send(gid, "团队面板说的话", caller="panel", meta={"via": "panel"})
        s.tasks.send(gid, "团队脚本说的话", caller="panel")
        await asyncio.sleep(0.35)
        rows = s.db.all("SELECT instruction, meta FROM tasks WHERE session_id = ? "
                        "ORDER BY created_at, rowid", (mid,))
        metas = {r["instruction"]: json.loads(r["meta"] or "{}") for r in rows}
        await s.stop()
        return metas

    metas = asyncio.run(seed())
    assert metas["团队面板说的话"].get("via") == "panel"
    assert "via" not in metas["团队脚本说的话"]
    cli_main(["session-says", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    lines = {line.split("\t", 1)[0]: line for line in out.splitlines()}
    assert lines["panel"].endswith("团队面板说的话")
    assert lines["api"].endswith("团队脚本说的话")


def test_team_panel_api_message_passes_via_panel(tmp_path, agent_roots):
    data = tmp_path / "data"
    data.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    state = State(data / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("reply")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        gid = c.post("/api/sessions", json={"cwd": str(proj), "team": True}).json()["id"]
        r = c.post(f"/api/sessions/{gid}/messages", json={"text": "面板团队消息"},
                   headers={"Origin": "http://localhost:8730"})
        assert r.status_code == 200, r.text
        meta = json.loads(state.db.get_task(r.json()["task_id"])["meta"] or "{}")
        assert meta.get("via") == "panel"
        r2 = c.post(f"/api/sessions/{gid}/messages", json={"text": "脚本团队消息"})
        assert r2.status_code == 200, r2.text
        meta2 = json.loads(state.db.get_task(r2.json()["task_id"])["meta"] or "{}")
        assert "via" not in meta2


# -- ⑦ 换 Agent 补充断言 -----------------------------------------------------------

@pytest.fixture
def api_client(tmp_path, monkeypatch, agent_roots):
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    state = State(data / "data.db")
    add_model(state.db, "m")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.proj = proj
        yield c
    state.db.close()


def test_put_agent_marks_stale_only_on_change_and_going_back_keeps_model(api_client, agent_roots):
    c = api_client
    db = c.state.db
    write_agent(agent_roots, "reviewer", "description: 评审\nmodel: {auto: low}\n")
    sid = c.post("/api/sessions", json={"cwd": str(c.proj)}).json()["id"]
    db.save_prompt_snapshot(sid, db.save_system_prompt("v1", "h1"))
    assert db.get_prompt_snapshot(sid)["stale"] == 0
    # main agent -> main agent: no name change, the snapshot stays warm.
    assert c.put(f"/api/sessions/{sid}", json={"agent": ""}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 0
    # main -> agent: name changed, stale + model follows the agent.
    assert c.put(f"/api/sessions/{sid}", json={"agent": "reviewer"}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 1
    session = db.get_session(sid)
    assert session["agent"] == "reviewer" and session["auto_order"] == "low"
    # the same agent saved again is not a change.
    db.save_prompt_snapshot(sid, db.save_system_prompt("v2", "h2"))
    assert c.put(f"/api/sessions/{sid}", json={"agent": "reviewer"}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 0
    # back to the General agent: name changed -> stale, but the model is untouched.
    assert c.put(f"/api/sessions/{sid}", json={"agent": ""}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 1
    session = db.get_session(sid)
    assert session["agent"] == "" and session["auto_order"] == "low"


def test_assistant_agent_change_syncs_model_and_marks_stale(api_client, agent_roots):
    c = api_client
    db = c.state.db
    write_agent(agent_roots, "asst-a", "description: 值守\nmodel: {auto: low}\n")
    sid = c.state.assistant.ensure_session()
    db.save_prompt_snapshot(sid, db.save_system_prompt("v1", "h1"))
    assert c.put("/api/assistant", json={"assistant_agent": "asst-a"}).status_code == 200
    session = db.get_session(sid)
    assert session["agent"] == "asst-a" and session["auto_order"] == "low"
    assert db.get_prompt_snapshot(sid)["stale"] == 1
    # saving the same agent again does not re-mark the snapshot.
    db.save_prompt_snapshot(sid, db.save_system_prompt("v2", "h2"))
    assert c.put("/api/assistant", json={"assistant_agent": "asst-a"}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 0


def test_integration_agent_change_syncs_model_and_marks_stale(api_client, agent_roots):
    c = api_client
    db = c.state.db
    write_agent(agent_roots, "int-a", "description: 接入\nmodel: {auto: low}\n")
    db.insert_session("s_int", str(c.proj), "chat", "接入", caller="integration:dingtalk")
    db.update_session("s_int", ext_source="dingtalk", auto_order="high")
    db.save_prompt_snapshot("s_int", db.save_system_prompt("v1", "h1"))
    assert c.put("/api/settings", json={"integration_agent": "int-a"}).status_code == 200
    session = db.get_session("s_int")
    assert session["agent"] == "int-a" and session["auto_order"] == "low"
    assert db.get_prompt_snapshot("s_int")["stale"] == 1


async def test_manual_compaction_marks_stale_when_switched_to_general(db, tmp_path, monkeypatch, agent_roots):
    add_model(db, "m")
    write_agent(agent_roots, "reviewer", "description: 评审\nprompt: |\n  你是评审者。\n")
    history = [{"role": "user", "content": "旧内容" * 400},
               {"role": "assistant", "content": "旧回复" * 400}]
    db.insert_session("s_chat", str(tmp_path), "chat", "对话", caller="panel", agent="reviewer")
    db.update_session("s_chat", messages=json.dumps(history, ensure_ascii=False))

    def step(body):
        # 用户在一个旧 Agent 的压缩轮还在跑时换回了通用 Agent。
        db.update_session("s_chat", agent="")
        return sse("摘要")

    fake = FakeLLM({"m": [step]})
    agent = Agent(db, Scheduler(db, random.Random(0)), None, fake.client())
    db.insert_task("t1", "", str(tmp_path), "panel", "s_chat", "compact")
    assert await agent.run(db.get_task("t1"), lambda t, d: None) == "摘要"
    snapshot = db.get_prompt_snapshot("s_chat")
    assert snapshot is not None
    # the snapshot was stored under this turn's agent, then marked stale again
    # because the conversation is now on the General agent.
    assert snapshot["stale"] == 1
    assert "你是评审者。" in db.get_system_prompt(snapshot["prompt_id"])["content"]
