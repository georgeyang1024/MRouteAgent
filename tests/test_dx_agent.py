"""dx ADR 0148: grep tool gating, internal flag, task-mode override, session-says."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from mrouteagent import agents
from mrouteagent.agent import Agent
from mrouteagent.app import State
from mrouteagent.cli import main as cli_main
from mrouteagent.tools.base import ToolContext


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
    assert "a.txt:1:hello world" in asyncio.run(handlers["grep"]({"pattern": "hello"}, ctx))
    # wildcard does not qualify
    assembled_wild = {"keys": {"tools_allow": ["*"], "tools_deny": []},
                      "tools_allow": ["*"], "tools_deny": [],
                      "switches": {}, "prompt": "", "mcp": []}
    handlers2, _ = agent.toolset({"id": sid, "cwd": str(tmp_path), "source": "chat", "options": "{}"},
                                 {}, ctx, assembled=assembled_wild)
    assert "grep" not in handlers2
    s.db.close()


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
