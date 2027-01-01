"""The /agent command and the status bar's agent (spec 0116 §9).

The display helpers are pure; the command test drives the Textual app with a
fake service, so it needs neither a running server nor a terminal.
"""

import asyncio

import pytest

from mrouteagent_tui.view import SessionView, agent_model_text, agent_overview


def test_status_bar_shows_the_agent_left_of_the_model():
    v = SessionView()
    v.model = "p/m"
    assert v.status_text(True).startswith("Agent 通用 agent · 模型 p/m")
    v.session = {"agent": "reviewer"}
    assert v.status_text(True).startswith("Agent reviewer · 模型 p/m")
    v.agent = ""  # the main agent is stored as an empty name
    assert "Agent 通用 agent" in v.status_text(True)


def test_agent_overview_marks_the_current_one_and_shows_the_model():
    items = [
        {"name": "reviewer", "source": "system", "ok": True, "model": {"auto": "high"},
         "subagents": False},
        {"name": "writer", "source": "project", "ok": True, "model": {"pin": "p/m"}},
        {"name": "gone", "source": "system", "ok": False, "errors": ["文件已删除"]},
    ]
    assert agent_model_text(None) == ""
    assert agent_model_text({"auto": "random"}) == "模型 随机"
    assert agent_model_text({"pin": "p/m"}) == "模型 p/m"
    text = agent_overview(items, "reviewer")
    assert "* 通用 agent" not in text
    assert "* reviewer · 模型 自动：high" in text
    assert "  writer · 模型 p/m、项目 agent" in text
    assert "  gone · 文件已删除" in text
    assert "* 通用 agent" in agent_overview(items, "")


def test_agent_overview_indents_children_and_marks_internal_under_parent():
    items = [
        {"name": "root", "source": "system", "ok": True, "parent": "", "internal": False},
        {"name": "kid", "source": "system", "ok": True, "parent": "root", "internal": True},
        {"name": "lonely", "source": "system", "ok": True, "parent": "", "internal": True},
        {"name": "ghost", "source": "system", "ok": True, "parent": "missing", "internal": True},
        {"name": "root", "source": "system", "ok": True, "parent": "x", "shadowed": True,
         "internal": False},
    ]
    text = agent_overview(items)
    lines = text.splitlines()
    assert "  root" in lines and sum(1 for line in lines if line.strip() == "root") == 1
    # internal with a valid parent is shown indented and marked; without one it stays hidden.
    assert "    kid · 辅助" in lines
    assert "lonely" not in text and "ghost" not in text
    # the shadowed duplicate does not appear as another row.
    assert sum(1 for line in lines if line.strip().startswith("root")) == 1


textual = pytest.importorskip("textual")
from mrouteagent_tui.app import ChatApp, Editor  # noqa: E402


class FakeService:
    def __init__(self):
        self.detail = {"id": "s1", "cwd": "/w", "agent": "", "options": {}, "tasks": []}
        self.calls: list[str] = []

    async def meta(self):
        return {"version": "test"}

    async def create_session(self, cwd, title=""):
        return self.detail

    async def session(self, session_id):
        return self.detail

    async def agents(self, cwd=""):
        assert cwd == "/w"
        return {"items": [{"name": "reviewer", "source": "system", "ok": True,
                           "model": {"auto": "high"}}]}

    async def set_agent(self, session_id, name):
        self.calls.append(name)
        self.detail["agent"] = name

    async def stream(self, session_id, after=0):
        await asyncio.Event().wait()
        yield {}

    async def activity(self, session_id):
        return {"items": [], "count": 0}

    async def skills(self, session_id):
        return []

    async def aclose(self):
        pass


async def test_agent_command_lists_switches_and_goes_back(tmp_path):
    svc = FakeService()
    app = ChatApp("http://x", "/w", service=svc)
    async with app.run_test() as pilot:
        for _ in range(100):
            if app.session_id:
                break
            await pilot.pause(0.02)
        assert app.session_id
        editor = app.query_one("#editor", Editor)
        status = lambda: str(app.query_one("#statusbar").content)  # noqa: E731
        lines = lambda: [b["text"] for b in app.view.blocks if b["kind"] == "system"]  # noqa: E731
        assert "Agent 通用 agent" in status()

        editor.load_text("/agent")
        await pilot.press("enter")
        assert "* 通用 agent" in lines()[-1] and "* reviewer" not in lines()[-1]

        editor.load_text("/agent reviewer")
        await pilot.press("enter")
        assert svc.calls == ["reviewer"] and app.view.agent == "reviewer"
        assert "Agent reviewer" in status()

        editor.load_text("/agent")
        await pilot.press("enter")
        assert "* reviewer" in lines()[-1]

        editor.load_text("/agent main")
        await pilot.press("enter")
        assert svc.calls == ["reviewer", ""] and app.view.agent == ""
        assert "Agent 通用 agent" in status()

        editor.load_text("/agent a b")
        await pilot.press("enter")
        assert lines()[-1].startswith("用法：/agent")
        assert svc.calls == ["reviewer", ""]
