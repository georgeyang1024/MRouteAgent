"""agent 团队群聊（ADR 0121）：建群、群时间线、级联删除。票 02；
无 @ 的通用链路（投递、结果回流、失败气泡）票 03。"""

import time

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app

FINAL = ("succeeded", "failed", "over_limit", "cancelled")


def wait_task(client, task_id, timeout=10.0):
    """轮次到终态；监听器在终态落库时同步写群时间线，所以拿到终态时行已在。"""
    end = time.time() + timeout
    while time.time() < end:
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] in FINAL:
            return task
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish")


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def timeline(client, gid):
    return client.get(f"/api/sessions/{gid}/team-messages").json()["items"]


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state  # 测试改脚本、改设置用
        c.fake = fake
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


def test_team_message_runs_in_the_general_member_and_the_reply_flows_back(client, work):
    """票 03 的主链路：无 @ 消息（本票一切消息都当无 @）投给通用成员会话跑一轮，
    轮次终态的最终回复写回群时间线；@ 原样保留不剔除。"""
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    general = next(m for m in members if m["agent"] == "")
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 你好 @broken"}).json()
    assert sent["is_team"] is True and sent["kind"] == "user"
    assert sent["task_id"].startswith("rcpt_")  # 真实回执
    # 轮次跑在通用成员会话里（装配走 ADR 0116 既有路径），群容器不跑轮次
    task = wait_task(client, sent["task_id"])
    assert task["status"] == "succeeded" and task["result"] == "hi there"
    assert task["session_id"] == general["session_id"]
    member_view = client.get(f"/api/sessions/{general['session_id']}").json()
    assert [t["id"] for t in member_view["tasks"]] == [sent["task_id"]]
    assert client.get(f"/api/sessions/{gid}").json()["tasks"] == []
    # 群时间线：用户行原样带 @，成员回复行带发言人、回执与最终回复
    items = timeline(client, gid)
    assert len(items) == 2
    assert items[0]["kind"] == "user" and items[0]["text"] == "@a1 你好 @broken" and items[0]["speaker"] == ""
    reply = items[1]
    assert reply["kind"] == "reply" and reply["speaker"] == ""  # 通用成员 speaker=''
    assert reply["task_id"] == sent["task_id"] and reply["text"] == "hi there"
    # 一行信息（耗时/模型/工具数）来自任务行
    assert reply["task"]["finished_at"] and reply["task"]["started_at"]
    assert reply["task"]["tool_calls"] == 0 and reply["task"]["models"]
    # 增量拉取的游标照旧
    assert client.get(f"/api/sessions/{gid}/team-messages?after={reply['id']}").json()["items"] == []
    # 点名的成员本轮不动（解析是票 04），a1 的成员会话没有轮次
    a1 = next(m for m in members if m["agent"] == "a1")
    assert client.get(f"/api/sessions/{a1['session_id']}").json()["tasks"] == []


def test_member_failure_shows_an_error_notice_in_the_group(client, work):
    """成员轮次失败：群视图在该成员位置有带错误信息的气泡，不静默。"""
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    client.fake.scripts["m"] = [httpx.ConnectError("refused")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "会失败的一条"}).json()
    task = wait_task(client, sent["task_id"])
    assert task["status"] == "failed" and task["error"]
    items = timeline(client, gid)
    assert len(items) == 2
    notice = items[1]
    assert notice["kind"] == "notice" and notice["task_id"] == sent["task_id"]
    assert notice["speaker"] == ""
    assert notice["text"] == task["error"] and "refused" in notice["text"]


def test_over_limit_conclusion_is_a_reply_and_a_bare_one_is_a_notice(client, work):
    """超限：有结论（部分结论）写 reply，没有结论写带错误信息的 notice。"""
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    client.state.db.set_setting("max_steps_chat", 1)
    tool = sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo 1"}}])
    client.fake.scripts["m"] = [tool, sse("部分结论")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "挖到底"}).json()
    task = wait_task(client, sent["task_id"])
    assert task["status"] == "over_limit" and task["result"] == "部分结论"
    items = timeline(client, gid)
    assert len(items) == 2 and items[1]["kind"] == "reply" and items[1]["text"] == "部分结论"
    assert items[1]["task_id"] == sent["task_id"]

    # 收尾那次调用也失败：没有结论，群里是错误气泡
    client.state.db.set_setting("auto_failover_models", 1)
    client.fake.scripts["m"] = [tool, httpx.Response(500, text="down")]
    sent2 = client.post(f"/api/sessions/{gid}/messages", json={"text": "再挖"}).json()
    task2 = wait_task(client, sent2["task_id"])
    assert task2["status"] == "over_limit" and not task2["result"]
    # 时间线现在是 user/reply/user/notice 四行，按回执找那条错误气泡
    wait_for(lambda: any(r["task_id"] == sent2["task_id"] for r in timeline(client, gid)))
    notice = next(r for r in timeline(client, gid) if r["task_id"] == sent2["task_id"])
    assert notice["kind"] == "notice" and notice["task_id"] == sent2["task_id"]
    assert notice["text"] == task2["error"] and "Reached the limit" in notice["text"]


def test_ordinary_conversation_turns_never_touch_a_group_timeline(client, work):
    """普通对话会话的轮次不写任何群时间线。"""
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    sent = client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"}).json()
    wait_task(client, sent["task_id"])
    assert timeline(client, gid) == []
    # 成员会话自己的历史照旧，群时间线只有群里的行
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    for m in members:
        assert client.get(f"/api/sessions/{m['session_id']}").json()["tasks"] == []


def test_delete_team_cascades_and_restore_brings_members_back(client, work):
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    member_ids = [m["session_id"] for m in members]
    client.post(f"/api/sessions/{gid}/messages", json={"text": "第一条"})
    wait_for(lambda: len(timeline(client, gid)) == 2)  # 用户行 + 通用成员的回复行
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
    items = timeline(client, gid)
    assert [m["kind"] for m in items] == ["user", "reply"]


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
