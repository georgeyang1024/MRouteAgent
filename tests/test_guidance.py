"""Operation guidance and the system prompt snapshots (ADR 0110)."""

from __future__ import annotations

import json
import random
import sqlite3
import tempfile
import time

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent, compose_system_prompt, system_prompt
from mrouteagent.app import State, create_app
from mrouteagent.db import Database
from mrouteagent.defaults import DEFAULT_MODE_PROMPTS, GUIDANCE_LEAD
from mrouteagent.memory import (GUIDANCE_ARCHIVE_KEYWORDS, GUIDANCE_ARCHIVE_MARKER, GUIDANCE_MAX_CHARS,
                            GUIDANCE_MAX_ENTRIES, Memory, MemoryInputError, memory_tools)
from mrouteagent.scheduler import Scheduler
from mrouteagent.tools.base import ToolContext


@pytest.fixture
def agent(db):
    a = Agent(db, Scheduler(db, random.Random(0)))
    yield a
    a.memory.close()


def ctx(cwd, session_id=None):
    return ToolContext(cwd=cwd, settings={}, task={"session_id": session_id} if session_id else {})


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_guidance_store_limits_and_eviction(agent):
    mem = agent.memory
    assert mem.guidance_entries() == [] and mem.guidance_rev() == 0
    for i in range(GUIDANCE_MAX_ENTRIES):
        assert mem.guidance_add(f"rule {i}")["id"] == i + 1
    with pytest.raises(MemoryInputError, match="100"):
        mem.guidance_add("x" * (GUIDANCE_MAX_CHARS + 1))
    with pytest.raises(MemoryInputError, match="empty"):
        mem.guidance_add("   ")
    assert mem.guidance_get(1)["text"] == "rule 0"
    assert mem.guidance_update(1, "changed")["text"] == "changed"
    # a full list evicts its smallest id instead of refusing the add (ADR 0110);
    # the evicted rule migrates into the memories as an archive entry, nothing is lost
    made = mem.guidance_add("the newest wins")
    assert made["id"] == GUIDANCE_MAX_ENTRIES + 1 and made["evicted"] == 1
    assert mem.guidance_get(1) is None and mem.guidance_get(2)["text"] == "rule 1"
    assert made["archived"] is not None
    kept = mem.get(made["archived"])
    assert kept["content"] == f"{GUIDANCE_ARCHIVE_MARKER}changed"  # entry #1's text after its update
    assert kept["keywords"] == GUIDANCE_ARCHIVE_KEYWORDS and kept["folder_name"] is None
    assert mem.search("guidance")[0] == 1  # the archive is findable
    # [e["id"] ...] newest-first assertions follow
    assert [e["id"] for e in mem.guidance_entries()] == list(range(GUIDANCE_MAX_ENTRIES + 1, 1, -1))
    # the panel lists the same order the prompt renders: newest (largest id) first
    assert [e["id"] for e in mem.guidance_list()] == list(range(GUIDANCE_MAX_ENTRIES + 1, 1, -1))
    assert len(mem.guidance_list()) == GUIDANCE_MAX_ENTRIES
    rev = mem.guidance_rev()
    mem.guidance_delete([3, 999])
    assert mem.guidance_rev() > rev and mem.guidance_get(3) is None
    assert len(mem.guidance_list()) == GUIDANCE_MAX_ENTRIES - 1
    assert mem.search("guidance")[0] == 1  # a panel delete deletes, it does not archive


async def test_guidance_tool_adds_and_reports_eviction(agent):
    tools = {t.name: t for t in memory_tools(agent.memory)}
    assert "delete_guidance" not in tools  # the model has no delete; overflow ages entries out
    # both writers carry the routing rule: operation rules to write_guidance,
    # facts, background and lessons to write_memory (ADR 0110, 0054)
    assert "operation rule for your own later work" in tools["write_guidance"].description
    assert "write_memory" in tools["write_guidance"].description
    assert "use write_guidance instead" in tools["write_memory"].description
    first = await tools["write_guidance"].handler({"text": "Keep the ticket number."}, ctx("/w", "s"))
    assert first.startswith("Saved guidance entry #1.")
    for i in range(GUIDANCE_MAX_ENTRIES - 1):
        await tools["write_guidance"].handler({"text": f"rule {i}"}, ctx("/w", "s"))
    added = await tools["write_guidance"].handler({"text": "Now the list is full."}, ctx("/w", "s"))
    assert "#21" in added and "#1" in added
    # the evicted entry moved into the memories, not lost (ADR 0110)
    assert "memory entry #" in added and "memory_search finds it" in added
    total, items = agent.memory.search("guidance")
    assert total == 1 and items[0]["content"].startswith(GUIDANCE_ARCHIVE_MARKER)
    assert agent.memory.guidance_get(1) is None
    assert len(agent.memory.guidance_entries()) == GUIDANCE_MAX_ENTRIES


def test_compose_guidance_switch_placement_and_legacy_compat(agent):
    agent.memory.guidance_add("Cite sources.")
    agent.memory.guidance_add("Report failures at once.")
    agent.db.set_setting("mode_prompt_chat", "<mode>CHAT MODE MARKER</mode>")
    with_guidance = compose_system_prompt(agent.db, "chat", ["memory_search"],
                                          guidance=agent.memory.guidance_entries())
    assert "<mode>CHAT MODE MARKER</mode>" in with_guidance
    assert GUIDANCE_LEAD in with_guidance
    # the lead routes "remember this" requests: rules stay here, facts go to memory
    assert "an operation rule you yourself should follow" in GUIDANCE_LEAD
    assert "write_memory" in GUIDANCE_LEAD
    assert DEFAULT_MODE_PROMPTS["memory"].index("goes to write_guidance as standing guidance") \
        < DEFAULT_MODE_PROMPTS["memory"].index("Search before writing. Use write_memory")
    assert "<standing_guidance>" in with_guidance and "</standing_guidance>" in with_guidance
    assert with_guidance.index(GUIDANCE_LEAD) < with_guidance.index("#1 Cite sources.") < with_guidance.index("</standing_guidance>")
    # the entries come newest first, and the section sits before the memory one
    assert with_guidance.index("#2 Report failures at once.") < with_guidance.index("#1 Cite sources.")
    assert with_guidance.index("<standing_guidance>") < with_guidance.index("<memory>")
    assert "#1 Cite sources." in with_guidance and "{guidance}" not in with_guidance
    assert "{session_id}" in with_guidance and "{cwd}" in with_guidance and "{date}" in with_guidance
    without = compose_system_prompt(agent.db, "chat", ["read"], guidance=agent.memory.guidance_entries())
    assert GUIDANCE_LEAD not in without and "{guidance}" not in without
    empty = compose_system_prompt(agent.db, "chat", ["memory_search"], guidance=[])
    assert GUIDANCE_LEAD not in empty and "{guidance}" not in empty
    # a template already carrying {guidance} keeps it where it put it
    agent.db.set_setting("system_prompt", "HEAD\n{guidance}\n{memory}\n{mode}\n")
    kept = system_prompt(agent.db, "chat", "/w", ["memory_search"], {}, "s",
                         guidance=agent.memory.guidance_entries())
    assert "#1 Cite sources." in kept and kept.index(GUIDANCE_LEAD) < kept.index("<memory>")
    # a template saved before the guidance existed gets the section before {memory};
    # one without {memory} gets it before {vision}
    agent.db.set_setting("system_prompt", "HEAD\n{memory}\n{mode}\n")
    patched = system_prompt(agent.db, "chat", "/w", ["memory_search"], {}, "s",
                            guidance=agent.memory.guidance_entries())
    assert "#1 Cite sources." in patched and patched.index(GUIDANCE_LEAD) < patched.index("<memory>")
    agent.db.set_setting("system_prompt", "HEAD\n{vision}\n{mode}\n")
    composed = system_prompt(agent.db, "chat", "/w", ["memory_search"], {}, "s",
                             guidance=agent.memory.guidance_entries())
    assert "#1 Cite sources." in composed and composed.index(GUIDANCE_LEAD) < composed.index("<memory>")


def test_snapshot_holds_within_the_day_and_refreshes_on_rollover(agent, db):
    db.insert_session("s", "/w", "chat")
    session = db.get_session("s")
    first = agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    snap = db.get_prompt_snapshot("s")
    version = db.get_system_prompt(snap["prompt_id"])
    assert version["content"] == compose_system_prompt(db, "chat", ["memory_search"])
    # a turn has run: the history is stored, and with it the snapshot starts
    # holding (an unstarted session composes from right now every time)
    db.update_session("s", messages=json.dumps([{"role": "user", "content": "hi"}]))
    session = db.get_session("s")
    cols = [r["name"] for r in db._conn.execute("PRAGMA table_info(sessions)")]
    assert not {"guidance", "guidance_rev", "guidance_stale"} & set(cols)
    assert not {"config_rev"} & {r["name"] for r in db._conn.execute("PRAGMA table_info(system_prompt_snapshots)")}
    # a guidance write does not break a same-day session's warm cache
    agent.memory.guidance_add("New entry.")
    assert agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {}) == first
    # the first turn of a later day recomposes: the date line broke the cache anyway
    db.execute("UPDATE system_prompt_snapshots SET updated_at = ?", (time.time() - 86400,))
    assert "#1 New entry." in agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    assert time.time() - db.get_prompt_snapshot("s")["updated_at"] < 60


def test_unstarted_session_takes_guidance_at_once(agent, db):
    """A session that has not run a turn yet has no prompt cache to protect:
    its prompt composes from right now every time, so guidance (and settings)
    saved after the session was created reach its first turn, and the info
    dialog's preview never pins it to the configuration of its creation."""
    db.insert_session("s", "/w", "chat")
    session = db.get_session("s")
    agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    assert db.get_prompt_snapshot("s") is not None
    agent.memory.guidance_add("First entry.")
    assert "#1 First entry." in agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    assert time.time() - db.get_prompt_snapshot("s")["updated_at"] < 60


def test_snapshot_stale_and_template_changes_wait_for_the_day(agent, db):
    db.insert_session("s", "/w", "chat")
    session = db.get_session("s")
    first = agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    db.update_session("s", messages=json.dumps([{"role": "user", "content": "hi"}]))
    session = db.get_session("s")
    # a template save alone leaves the same-day snapshot alone: no edit breaks
    # a warm cache, the session picks the new template up on a later day
    db.set_setting("system_prompt", "CUSTOM {mode} {memory}")
    assert agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {}) == first
    db.execute("UPDATE system_prompt_snapshots SET updated_at = ?", (time.time() - 86400,))
    assert "CUSTOM" in agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    # a switch change marks the snapshot stale and refreshes at once
    db.set_setting("system_prompt", "NEWER {mode} {memory}")
    db.mark_prompt_snapshot_stale("s")
    assert "NEWER" in agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    assert db.get_prompt_snapshot("s")["stale"] == 0


def test_versions_dedupe_and_compaction_forces_refresh(agent, db):
    db.insert_session("a", "/wa", "chat")
    db.insert_session("b", "/wb", "chat")
    agent.session_system_prompt(db.get_session("a"), "chat", "/wa", ["memory_search"], {})
    agent.session_system_prompt(db.get_session("b"), "chat", "/wb", ["memory_search"], {})
    assert db.get_prompt_snapshot("a")["prompt_id"] == db.get_prompt_snapshot("b")["prompt_id"]
    assert db.one("SELECT COUNT(*) n FROM system_prompts")["n"] == 1
    session = db.get_session("a")
    before = agent.session_system_prompt(session, "chat", "/wa", ["memory_search"], {})
    agent.memory.guidance_add("Latest entry.")
    agent.refresh_session_prompt(session, "chat", ["memory_search"])
    after = agent.session_system_prompt(session, "chat", "/wa", ["memory_search"], {})
    assert before != after and "#1 Latest entry." in after


def test_assistant_mode_slot_and_plain_paragraph_fallback(agent, db):
    from mrouteagent.assistant import ASSISTANT_CALLER
    db.insert_session("s", "/w", "chat", caller=ASSISTANT_CALLER)
    session = db.get_session("s")
    db.set_setting("assistant_input_mode", "<mode>Keep {session_id} literal.</mode>")
    prompt = agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {})
    assert "<mode>Keep {session_id} literal.</mode>" in prompt and "{mode}" not in prompt
    db.set_setting("assistant_input_mode", "Plain assistant paragraph.")
    prompt = agent.session_system_prompt(session, "chat", "/w", ["memory_search"], {}, refresh=True)
    assert "Plain assistant paragraph." in prompt and "{mode}" not in prompt


def test_purge_removes_snapshots(agent, db):
    pid = db.save_system_prompt("x", "x")
    for sid in ("a", "b"):
        db.insert_session(sid, "/w", "chat")
        db.save_prompt_snapshot(sid, pid)
    db.purge_session("a")
    assert db.get_prompt_snapshot("a") is None
    db.execute("UPDATE sessions SET updated_at = 0 WHERE id = 'b'")
    assert db.purge_older_than(1) == 1
    assert db.get_prompt_snapshot("b") is None


def test_guidance_db_tables_rename_in_place(tmp_path):
    """A memory.db from the rules-rename detour (ADR 0110) keeps its rows:
    the rules tables are renamed back, ids and timestamps intact."""
    old = sqlite3.connect(str(tmp_path / "memory.db"))
    old.executescript("""
CREATE TABLE rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE rules_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  updated REAL NOT NULL DEFAULT 0
);
INSERT INTO rules(text, created_at, updated_at) VALUES('Keep the ticket number.', 1.0, 2.0);
INSERT INTO rules_meta(id, updated) VALUES(1, 2.5);
""")
    old.commit()
    old.close()
    mem = Memory(str(tmp_path / "data.db"))
    try:
        rows = mem.guidance_list()
        assert [r["id"] for r in rows] == [1] and rows[0]["text"] == "Keep the ticket number."
        assert mem.guidance_rev() == 2.5
        assert mem._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'rules'").fetchone() is None
        assert mem.guidance_add("Another entry.")["id"] == 2
    finally:
        mem.close()


def test_settings_store_loses_the_guidance_section(tmp_path):
    """A settings store from the editable-guidance era (ADR 0110): the saved
    guidance section setting goes, as does the six-hour era's stamp setting,
    while the saved template keeps its {guidance} line — it is the
    placeholder the standing_guidance section fills now."""
    db = Database(tmp_path / "data.db")
    db.set_setting("mode_prompt_guidance", "<guidance>old section</guidance>")
    db.set_setting("prompt_config_rev", 123.0)
    db.set_setting("system_prompt", "HEAD\n{guidance}\n{memory}\n{mode}\n")
    db.close()
    db = Database(tmp_path / "data.db")
    try:
        assert db.get_setting("mode_prompt_guidance") is None
        assert db.get_setting("prompt_config_rev") is None
        assert db.get_setting("system_prompt") == "HEAD\n{guidance}\n{memory}\n{mode}\n"
    finally:
        db.close()


def test_api_guidance_crud_and_eviction(client):
    got = client.get("/api/memory/guidance").json()
    assert got == {"items": [], "updated_at": 0, "max_entries": 20, "max_chars": 100}
    made = client.post("/api/memory/guidance", json={"text": "First entry."}).json()
    assert made["id"] == 1 and made["text"] == "First entry." and made["evicted"] is None
    changed = client.put("/api/memory/guidance/1", json={"text": "Changed entry."}).json()
    assert changed["text"] == "Changed entry."
    assert client.put("/api/memory/guidance/99", json={"text": "x"}).status_code == 404
    assert client.post("/api/memory/guidance", json={"text": "x" * 101}).status_code == 400
    for _ in range(19):
        assert client.post("/api/memory/guidance", json={"text": "x"}).status_code == 200
    full = client.post("/api/memory/guidance", json={"text": "one more"}).json()
    assert full["evicted"] == 1 and full["archived"] is not None
    # the panel lists newest first, like the prompt does
    assert client.get("/api/memory/guidance").json()["items"][0]["id"] == 21
    assert client.post("/api/memory/guidance/delete", json={"ids": [2]}).json() == {"deleted": 1}


def test_api_dialog_shows_guidance_added_after_the_session(client):
    """The bug the info dialog had: opening it pinned a snapshot on a session
    that had not run a turn, so guidance added later stayed invisible for six
    hours — for the dialog and for the session's first turn alike."""
    cwd = tempfile.mkdtemp(prefix="guidance-dialog-")
    sid = client.post("/api/sessions", json={"cwd": cwd}).json()["id"]
    assert GUIDANCE_LEAD not in client.get(f"/api/sessions/{sid}/info").json()["system_prompt"]
    assert client.post("/api/memory/guidance", json={"text": "Panel entry."}).status_code == 200
    assert "#1 Panel entry." in client.get(f"/api/sessions/{sid}/info").json()["system_prompt"]


def test_api_session_switches_and_settings_move_snapshots(client, tmp_path):
    state = client.state
    db = state.db
    work = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()
    sid = work["id"]
    pid = db.save_system_prompt("x", "x")
    db.save_prompt_snapshot(sid, pid)
    task_id = "t"
    db.insert_session(task_id, str(tmp_path), "mcp")
    db.save_prompt_snapshot(task_id, pid)
    assert client.put("/api/sessions/" + sid, json={"memory": False}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 1
    db.save_prompt_snapshot(sid, pid)
    assert client.put("/api/sessions/" + sid, json={"memory": False}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 0  # same value: no refresh
    assert db.get_prompt_snapshot(task_id)["stale"] == 0
    # a template or section save starts no wait and breaks no cache: the
    # snapshots stay as they are and the day rollover carries the change
    assert client.put("/api/settings", json={"system_prompt": "CUSTOM {mode}"}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 0
    assert client.put("/api/settings", json={"task_memory": False}).status_code == 200
    assert db.get_prompt_snapshot(task_id)["stale"] == 1
    assert client.put("/api/settings", json={"mode_prompts": {"vision": ""}}).status_code == 200
    assert db.get_prompt_snapshot(task_id)["stale"] == 1
