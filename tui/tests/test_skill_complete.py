"""Skill completion in the TUI (ADR 0090): pilot-level tests with a fake
service; no terminal and no server needed. The rules themselves are pure
functions, so the tests only press keys and look at the editor and popup."""

import asyncio

import pytest

from mrouteagent_tui.skill_complete import apply_skill, filter_skills, move_active, skill_query

SKILLS = [
    {"name": "code-review", "description": "Review changes", "system": False},
    {"name": "Codebase", "description": "Notes about the codebase", "system": False},
    {"name": "tdd", "description": "Test first", "system": True},
]


def test_the_rules_match_the_panel():
    assert skill_query("/co") == "co"
    assert skill_query("/") == ""
    assert skill_query(" /co") == "co"
    assert skill_query("/co body") is None
    assert skill_query("hello /co") is None
    assert [s["name"] for s in filter_skills(SKILLS, "CO")] == ["code-review", "Codebase"]
    assert apply_skill("/co body text", "code-review") == ("/code-review body text", 13)
    assert move_active(3, 2, 1) == 0


textual = pytest.importorskip("textual")
from textual.widgets import OptionList  # noqa: E402

from mrouteagent_tui.app import ChatApp, Editor  # noqa: E402


class FakeService:
    def __init__(self):
        self.sent: list[str] = []
        self.skill_calls = 0

    def _detail(self):
        return {"id": "s1", "cwd": "/w", "options": {}, "tasks": []}

    async def meta(self):
        return {"version": "test"}

    async def create_session(self, cwd, title=""):
        return self._detail()

    async def session(self, session_id):
        return self._detail()

    async def stream(self, session_id, after=0):
        await asyncio.Event().wait()
        yield {}

    async def activity(self, session_id):
        return {"items": [], "count": 0}

    async def skills(self, session_id):
        self.skill_calls += 1
        return SKILLS

    async def interject(self, session_id, text, attachments=None):
        self.sent.append(text)
        return {"task_id": "t1"}

    async def aclose(self):
        pass


async def _ready(pilot, app):
    for _ in range(100):
        if app.session_id:
            break
        await pilot.pause(0.02)
    editor = app.query_one("#editor", Editor)
    menu = app.query_one("#skill-menu", OptionList)
    return editor, menu


async def test_slash_popup_filters_navigates_and_inserts(tmp_path):
    svc = FakeService()
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, menu = await _ready(pilot, app)
        assert not menu.has_class("visible")

        editor.load_text("/")
        await pilot.pause(0.05)
        assert menu.has_class("visible") and menu.option_count == 3
        assert svc.skill_calls == 1  # fetched once, then reused
        assert "系统" in str(menu.get_option_at_index(2).prompt)

        editor.load_text("/CO")
        await pilot.pause(0.05)
        assert menu.option_count == 2  # substring, case-insensitive, order kept
        await pilot.press("down")
        assert app._skill_active == 1
        await pilot.press("enter")
        assert editor.text == "/Codebase "  # Enter confirms, never sends
        assert svc.sent == []
        assert not menu.has_class("visible")

        editor.load_text("/td")
        await pilot.pause(0.05)
        assert svc.skill_calls == 1
        await pilot.press("tab")
        assert editor.text == "/tdd "
        assert not menu.has_class("visible")


async def test_no_match_placeholder_esc_and_space_close(tmp_path):
    svc = FakeService()
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, menu = await _ready(pilot, app)

        editor.load_text("/zzz")
        await pilot.pause(0.05)
        assert menu.has_class("visible") and menu.option_count == 1
        assert menu.get_option_at_index(0).disabled
        await pilot.press("enter")  # no match: Enter still must not send
        assert svc.sent == [] and editor.text == "/zzz"

        editor.load_text("/co")
        await pilot.pause(0.05)
        await pilot.press("escape")
        assert not menu.has_class("visible")
        await pilot.pause(0.05)
        assert not menu.has_class("visible")  # Esc stays closed for this query

        editor.load_text("/co ")
        await pilot.pause(0.05)
        assert not menu.has_class("visible")  # the name field ended
        editor.load_text("just a message")
        await pilot.press("enter")
        assert svc.sent == ["just a message"]  # closed again: Enter sends as usual
