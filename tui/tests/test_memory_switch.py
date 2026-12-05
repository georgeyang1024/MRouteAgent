"""The memory switch in the TUI (ADR 0054): the status bar and /memory on|off.
The service is a fake object; no terminal and no server needed."""

import asyncio

import pytest

from mrouteagent_tui.view import SessionView


def test_status_bar_shows_the_memory_switch():
    v = SessionView()
    assert "记忆 开" in v.status_text(True)  # on unless the session says off
    v.session = {"id": "s1", "options": {"memory": False}}
    assert "记忆 关" in v.status_text(True)
    v.memory = True
    assert v.session["options"]["memory"] is True and "记忆 开" in v.status_text(True)


textual = pytest.importorskip("textual")
from mrouteagent_tui.app import ChatApp, Editor  # noqa: E402


class FakeService:
    """What ChatApp asks of the service, recorded."""

    def __init__(self, memory=True):
        self.memory = memory
        self.calls: list[bool] = []

    def _detail(self):
        return {"id": "s1", "cwd": "/w", "options": {"memory": self.memory}, "tasks": []}

    async def meta(self):
        return {"version": "test"}

    async def create_session(self, cwd, title=""):
        return self._detail()

    async def session(self, session_id):
        return self._detail()

    async def stream(self, session_id, after=0):
        await asyncio.Event().wait()  # no events; lives until the app closes
        yield {}

    async def activity(self, session_id):
        return {"items": [], "count": 0}

    async def skills(self, session_id):
        return []

    async def set_memory(self, session_id, on):
        self.calls.append(on)
        self.memory = on

    async def aclose(self):
        pass


async def test_memory_command_sets_and_shows_the_switch(tmp_path):
    svc = FakeService(memory=True)
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        for _ in range(100):
            if app.session_id:
                break
            await pilot.pause(0.02)
        assert app.session_id
        editor = app.query_one("#editor", Editor)
        status = lambda: str(app.query_one("#statusbar").content)  # noqa: E731
        lines = lambda: [b["text"] for b in app.view.blocks if b["kind"] == "system"]  # noqa: E731
        assert "记忆 开" in status()

        editor.load_text("/memory off")
        await pilot.press("enter")
        assert svc.calls == [False] and app.view.memory is False
        assert "记忆 关" in status()

        editor.load_text("/memory")
        await pilot.press("enter")
        assert lines()[-1].startswith("记忆：关")

        editor.load_text("/memory on")
        await pilot.press("enter")
        assert svc.calls == [False, True] and "记忆 开" in status()

        editor.load_text("/memory maybe")
        await pilot.press("enter")
        assert lines()[-1].startswith("用法：/memory")
        assert svc.calls == [False, True]
