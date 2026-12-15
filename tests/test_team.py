"""agent 团队群聊（ADR 0121）：建群、群时间线、级联删除。票 02。"""

import time

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        yield c


@pytest.fixture
def work(tmp_path):
    """带一个项目 agent 的工作目录：a1.yaml 可用，broken.yaml 加载失败。"""
    (tmp_path / ".git").mkdir()
    agents_dir = tmp_path / ".agents" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "a1.yaml").write_text("description: 测试 agent\n", encoding="utf-8")
    (agents_dir / "broken.yaml").write_text("model: [不合法\n", encoding="utf-8")
    return tmp_path


def test_create_team_makes_group_and_member_sessions(client, work):
    session = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()
    assert session["source"] == "team" and session["title"] == "👥 agent团队"
    gid = session["id"]
    # 成员：通用 agent（agent=''）排第一，可用 agent 全量拉入，坏的（broken）不进
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    assert [m["agent"] for m in members] == ["", "a1"]
    assert all(m["ext_source"] == "member" and m["team_id"] == gid for m in members)
    # 成员会话不进会话列表；群容器进
    listing = client.get("/api/sessions").json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == gid
    # 群容器不跑轮次
    assert client.get(f"/api/sessions/{gid}").json()["tasks"] == []


def test_team_message_lands_in_timeline_not_in_turns(client, work):
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 你好 @broken"}).json()
    assert sent["is_team"] is True and sent["kind"] == "user" and sent["task_id"] == ""
    items = client.get(f"/api/sessions/{gid}/team-messages").json()["items"]
    assert len(items) == 1
    assert items[0]["kind"] == "user" and items[0]["text"] == "@a1 你好 @broken" and items[0]["speaker"] == ""
    # 增量拉取
    assert client.get(f"/api/sessions/{gid}/team-messages?after={items[0]['id']}").json()["items"] == []
    # 不创建任何轮次；再次发送同样落库
    client.post(f"/api/sessions/{gid}/messages", json={"text": "再来一条"})
    assert len(client.get(f"/api/sessions/{gid}/team-messages").json()["items"]) == 2
    assert client.get(f"/api/sessions/{gid}").json()["tasks"] == []


def test_delete_team_cascades_and_restore_brings_members_back(client, work):
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    member_ids = [m["session_id"] for m in members]
    client.post(f"/api/sessions/{gid}/messages", json={"text": "第一条"})
    client.delete(f"/api/sessions/{gid}")
    # 成员跟着进回收站（软删除）
    import sqlite3
    for mid in member_ids:
        row = client.get(f"/api/sessions/{mid}")
        assert row.status_code == 404
    # 回收站只显示群容器，成员不单独出现
    trash = client.get("/api/trash").json()
    assert [t["id"] for t in trash["items"]] == [gid]
    # 回收站里时间线还在；恢复群时成员跟回、消息不丢
    client.post(f"/api/sessions/{gid}/restore")
    members_after = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    assert [m["agent"] for m in members_after] == ["", "a1"]
    assert len(client.get(f"/api/sessions/{gid}/team-messages").json()["items"]) == 1


def test_purge_team_removes_members_and_timeline(client, work):
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    member_ids = [m["session_id"] for m in members]
    client.post(f"/api/sessions/{gid}/messages", json={"text": "会消失的一条"})
    client.delete(f"/api/sessions/{gid}")
    client.delete(f"/api/trash/{gid}")
    import sqlite3
    path = work / "data.db"
    # 成员会话行、群容器行与群时间线都不在了
    state_rows = sqlite3.connect(path).execute(
        "SELECT COUNT(*) FROM sessions WHERE id IN (?, ?)",
        (gid, member_ids[0])).fetchone()[0]
    assert state_rows == 0
    left = sqlite3.connect(path).execute(
        "SELECT COUNT(*) FROM team_messages WHERE group_id = ?", (gid,)).fetchone()[0]
    assert left == 0


def test_regular_session_flow_unchanged(client, work):
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"}).json()["task_id"].startswith("rcpt_")
    assert client.get(f"/api/sessions/{sid}/team-messages").status_code == 404


def test_old_database_gets_team_columns(tmp_path):
    import sqlite3

    from mrouteagent.db import Database

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', cwd TEXT NOT NULL,
          source TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',
          model_id INTEGER, auto_order TEXT, last_model_id INTEGER, marker TEXT NOT NULL DEFAULT '',
          flag TEXT NOT NULL DEFAULT '', ext_source TEXT NOT NULL DEFAULT '', ext_conversation TEXT NOT NULL DEFAULT '',
          options TEXT NOT NULL DEFAULT '{}', messages TEXT NOT NULL DEFAULT '[]',
          created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL);
    """)
    con.close()
    db = Database(path)
    cols = [r["name"] for r in db.all("PRAGMA table_info(sessions)")]
    assert "team_id" in cols
    db.close()
