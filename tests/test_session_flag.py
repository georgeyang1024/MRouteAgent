"""The mark status of a session (ADR 0056): one status in the list, the mark the
user set or else the last turn's. Follow-up stays until the user changes it;
done and a cleared status give way as soon as a turn of the session moves."""

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app


def flag_of(db, sid):
    return db.get_session(sid)["flag"]


def test_a_turn_moving_overwrites_done_cancelled_and_cleared_but_not_follow_up_or_in_progress(db):
    db.insert_session("s1", "/w", "chat")
    db.insert_task("t1", "first", "/w", "", session_id="s1", mode="chat")
    for mark in ("done", "cancelled", "cleared"):
        db.update_session("s1", flag=mark)
        db.update_task("t1", context_tokens=5)  # not a status: nothing moves
        assert flag_of(db, "s1") == mark
        db.update_task("t1", status="running")
        assert flag_of(db, "s1") == ""
    db.update_session("s1", flag="done")
    db.insert_task("t2", "a new turn", "/w", "", session_id="s1", mode="chat")  # whatever sent it
    assert flag_of(db, "s1") == ""
    for mark in ("follow_up", "in_progress"):
        db.update_session("s1", flag=mark)
        db.insert_task("t3" + mark, "another", "/w", "", session_id="s1", mode="chat")
        db.update_task("t3" + mark, status="running")
        db.update_task("t3" + mark, status="failed")
        assert flag_of(db, "s1") == mark
    # another session's turns leave this one alone
    db.update_session("s1", flag="done")
    db.insert_session("s2", "/w", "chat")
    db.insert_task("t4", "elsewhere", "/w", "", session_id="s2", mode="chat")
    assert flag_of(db, "s1") == "done"


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_the_list_shows_one_status(client, tmp_path):
    db = client.state.db
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path), "title": "talk", "flag": "done"}).json()["id"]
    assert db.get_session(sid)["flag"] == ""  # a new session starts unmarked
    db.insert_task("t1", "hi", str(tmp_path), "", session_id=sid, mode="chat")
    db.update_task("t1", status="cancelled")
    row = lambda: next(i for i in client.get("/api/sessions", params={"source": "chat"}).json()["items"] if i["id"] == sid)
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("cancelled", "cancelled", "")

    before = db.get_session(sid)["updated_at"]
    assert client.put(f"/api/sessions/{sid}", json={"flag": "done"}).status_code == 200
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("done", "cancelled", "done")
    assert db.get_session(sid)["updated_at"] == before  # marking does not move the session up the list
    assert client.get(f"/api/sessions/{sid}").json()["flag"] == "done"

    # follow-up covers even a turn in progress; the turn's own status stays readable
    client.put(f"/api/sessions/{sid}", json={"flag": "follow_up"})
    db.update_task("t1", status="running")
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("follow_up", "running", "follow_up")

    # clearing shows nothing until the next turn moves
    client.put(f"/api/sessions/{sid}", json={"flag": ""})
    assert (row()["status"], row()["turn_status"], row()["flag"]) == (None, "running", "")
    assert client.get(f"/api/sessions/{sid}").json()["flag"] == ""
    db.update_task("t1", status="succeeded")
    assert (row()["status"], row()["flag"]) == ("succeeded", "")

    assert client.put(f"/api/sessions/{sid}", json={"flag": "urgent"}).status_code == 400

    # cancelled by hand shows like a cancelled turn, and gives way to the next turn like done
    client.put(f"/api/sessions/{sid}", json={"flag": "cancelled"})
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("cancelled", "succeeded", "cancelled")
    db.insert_task("t2", "again", str(tmp_path), "", session_id=sid, mode="chat")
    assert (row()["status"], row()["flag"]) == ("queued", "")

    # in progress: the running dots while a turn runs, the mark itself otherwise; it stays
    client.put(f"/api/sessions/{sid}", json={"flag": "in_progress"})
    assert (row()["status"], row()["flag"]) == ("in_progress", "in_progress")  # t2 only queued
    db.update_task("t2", status="running")
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("running", "running", "in_progress")
    db.update_task("t2", status="failed")
    assert (row()["status"], row()["turn_status"], row()["flag"]) == ("in_progress", "failed", "in_progress")


def test_a_message_from_a_person_clears_any_mark(client, tmp_path):
    db = client.state.db
    for mark in ("in_progress", "follow_up", "done", "cancelled"):
        sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
        client.put(f"/api/sessions/{sid}", json={"flag": mark})
        assert db.get_session(sid)["flag"] == mark
        assert client.post(f"/api/sessions/{sid}/messages", json={"text": "继续"}).status_code == 200
        assert db.get_session(sid)["flag"] == ""
    # a scheduled message does not come this way: its turn is only a turn moving, which follow-up outlasts
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    client.put(f"/api/sessions/{sid}", json={"flag": "follow_up"})
    db.insert_task("t_sched", "[定时任务 sch_1]\n提醒", str(tmp_path), "schedule", session_id=sid, mode="chat")
    assert db.get_session(sid)["flag"] == "follow_up"
