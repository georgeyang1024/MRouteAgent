"""The archive (ADR 0067): a hard-deleted session keeps its conversation text -
per turn the user message and the final reply; tool calls, tool results and
traces go for good. Read-only, swept after the retention."""

import json
import time


def build_turn(db, task_id: str, instruction: str, steps: list[str], final: str,
               mode: str = "chat", session_id: str | None = None, status: str = "succeeded"):
    """A turn as the agent would record it: the instruction, some middle steps
    (model calls with tool calls and results), the final model call."""
    db.insert_task(task_id, instruction, "/tmp", "panel", mode=mode, session_id=session_id)
    db.update_task(task_id, status=status)
    for step in steps:
        db.add_event(task_id, "llm_call", {"content": "", "tool_calls": [{"id": "c1", "name": "bash", "arguments": "{}"}]})
        db.add_event(task_id, "tool_result", {"text": step})
    if final:
        db.add_event(task_id, "llm_call", {"content": final, "tool_calls": []})


async def test_purge_archives_the_conversation(db):
    build_turn(db, "t1", "how is the build?", ["running make..."], "It passes.")
    build_turn(db, "t2", "and now?", [], "All green.", session_id="s_t1")
    build_turn(db, "t3", "[COMPACT] summarize", [], "the summary", mode="compact", session_id="s_t1")
    build_turn(db, "t4", "broken turn", ["looked around"], "", status="failed", session_id="s_t1")
    sid = db.get_session("s_t1")["id"]
    db.soft_delete_session(sid)

    db.purge_session(sid)
    assert db.get_session(sid) is None
    assert db.get_task("t1") is None and db.list_events("t1") == []

    assert db.count_archived() == 1
    row = db.get_archived(sid)
    assert row["title"] == "how is the build?" and row["cwd"] == "/tmp"
    turns = [(m["user_text"], m["assistant_text"], m["status"]) for m in row["messages"]]
    # The compaction is no conversation turn (ADR 0050) and is left out; the
    # failed turn keeps the last text the model produced.
    assert turns == [("how is the build?", "It passes.", "succeeded"),
                     ("and now?", "All green.", "succeeded"),
                     ("broken turn", "", "failed")]
    blob = json.dumps(row)
    assert "running make..." not in blob and "looked around" not in blob  # tool results stay out


async def test_purge_older_than_archives_too(db, tmp_path):
    build_turn(db, "old", "old question", [], "old answer")
    build_turn(db, "fresh", "fresh question", [], "fresh answer")
    build_turn(db, "busy", "busy question", [], "busy answer")
    db.update_task("busy", status="running")
    db.update_session("s_old", updated_at=1.0)
    db.update_session("s_busy", updated_at=1.0)
    assert db.purge_older_than(30) == 1  # a running turn keeps its session
    assert db.get_session("s_old") is None and db.get_task("old") is None
    assert db.count_archived() == 1
    row = db.get_archived("s_old")
    assert [(m["user_text"], m["assistant_text"]) for m in row["messages"]] == [("old question", "old answer")]


def test_archives_are_swept_after_their_retention(db):
    build_turn(db, "t1", "q", [], "a")
    sid = db.get_session("s_t1")["id"]
    db.purge_session(sid)
    assert db.count_archived() == 1
    assert db.purge_archives_older_than(30) == 0  # fresh: kept
    db.execute("UPDATE archived_sessions SET archived_at = ? WHERE id = ?", (time.time() - 31 * 86400, sid))
    assert db.purge_archives_older_than(30) == 1
    assert db.count_archived() == 0 and db.get_archived(sid) is None


def test_archive_lists_newest_first_and_pages(db):
    for i, task_id in enumerate(("t1", "t2", "t3")):
        build_turn(db, task_id, f"q{i}", [], f"a{i}")
        sid = db.get_session(f"s_{task_id}")["id"]
        db.purge_session(sid)
        db.execute("UPDATE archived_sessions SET archived_at = ? WHERE id = ?", (1000.0 + i, sid))
    assert [r["id"] for r in db.list_archived()] == ["s_t3", "s_t2", "s_t1"]
    assert all(r["turns"] == 1 for r in db.list_archived())
    assert [r["id"] for r in db.list_archived(limit=2)] == ["s_t3", "s_t2"]
    assert [r["id"] for r in db.list_archived(limit=2, offset=2)] == ["s_t1"]


def test_archiving_twice_replaces_the_old_rows(db):
    build_turn(db, "t1", "q", [], "a")
    sid = db.get_session("s_t1")["id"]
    db.purge_session(sid)
    db.insert_session(sid, "/tmp", "mcp", "again")  # the same id, purged again
    db.purge_session(sid)
    assert db.count_archived() == 1
    assert len(db.get_archived(sid)["messages"]) == 0  # the old turn text went with the replace


def test_archive_of_a_session_without_turns(db):
    db.insert_session("s_empty", "/tmp", "mcp", "empty")
    db.purge_session("s_empty")
    assert db.get_archived("s_empty")["messages"] == []
    db.purge_session("s_never_existed")  # silently nothing
    assert db.count_archived() == 1


def test_archive_retention_setting_bounds(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        assert client.get("/api/settings").json()["archive_retention_days"] == 30
        for bad in (6, 6.9, 366, 0):
            assert client.put("/api/settings", json={"archive_retention_days": bad}).status_code == 400
        assert client.put("/api/settings", json={"archive_retention_days": 7}).status_code == 200
        assert client.put("/api/settings", json={"archive_retention_days": 365}).status_code == 200
        assert client.get("/api/settings").json()["archive_retention_days"] == 365


def test_archives_api_read_only(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    db = state.db
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
        build_turn(db, "t1", "hello", ["tool output"], "hi there", session_id=sid)
        build_turn(db, "t2", "again", [], "second answer", session_id=sid)
        db.soft_delete_session(sid)

        assert client.delete(f"/api/trash/{sid}").status_code == 200  # purge from the bin
        assert db.get_session(sid) is None
        assert client.get(f"/api/sessions/{sid}").status_code == 404

        out = client.get("/api/archives").json()
        assert out["total"] == 1 and out["items"][0]["id"] == sid and out["items"][0]["turns"] == 2

        row = client.get(f"/api/archives/{sid}").json()
        assert [(m["user_text"], m["assistant_text"]) for m in row["messages"]] == \
            [("hello", "hi there"), ("again", "second answer")]
        blob = json.dumps(row)
        assert "tool output" not in blob
        assert client.get("/api/archives/nope").status_code == 404

        # read-only: no delete, no restore
        assert client.delete(f"/api/archives/{sid}").status_code == 405
        assert client.post(f"/api/archives/{sid}/restore").status_code == 404