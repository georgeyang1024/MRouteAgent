"""agent 团队群聊（ADR 0121）：建群、群时间线、级联删除。票 02；
无 @ 的通用链路（投递、结果回流、失败气泡）票 03。"""

import asyncio
import json
import random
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
    (agents_dir / "b2.yaml").write_text("description: 第二个测试 agent\n", encoding="utf-8")
    (agents_dir / "broken.yaml").write_text("model: [不合法\n", encoding="utf-8")
    return tmp_path


def test_create_team_makes_group_and_member_sessions(client, work):
    session = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()
    assert session["source"] == "team" and session["title"] == "👥 agent团队"
    gid = session["id"]
    # 成员：通用 agent（agent=''）排第一，可用 agent 全量拉入，坏的（broken）不进
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    names = [m["agent"] for m in members]
    assert names[:3] == ["", "a1", "b2"]  # 本机还装了系统 agent，后面还会有别的成员
    assert all(m["team_id"] == gid for m in members)
    # 成员不设 ext_source：那会把轮次装配切到接入位置（_ticket 发现的坑）
    import sqlite3 as _sq
    row = _sq.connect(str(work / "data.db")).execute(
        "SELECT ext_source FROM sessions WHERE id = ?", (members[0]["session_id"],)).fetchone()
    assert row[0] == ""
    # 成员会话不进会话列表；群容器进
    listing = client.get("/api/sessions").json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == gid
    # 群容器不跑轮次
    assert client.get(f"/api/sessions/{gid}").json()["tasks"] == []


def test_create_team_applies_the_general_members_settings_and_agent_models(client, work):
    """ADR 0121 §6: the General member runs with the chat settings chosen when
    the team was created (model, switches, limits). Member agents carry their
    own YAML `model` key (ADR 0116 §6) — applied at creation, so a member round
    really talks with the model its agent defines."""
    db = client.state.db
    pid = db.one("SELECT provider_id FROM models LIMIT 1")["provider_id"]
    pinned = db.execute(
        "INSERT INTO models(provider_id, model, label, tier, context_window, enabled) "
        "VALUES(?, ?, '', 5, 50000, 1)", (pid, "member-pin")).lastrowid
    (work / ".agents" / "agents" / "a1.yaml").write_text(
        f"description: 钉模型\nmodel: {{pin: 'fake/member-pin'}}\n", encoding="utf-8")
    (work / ".agents" / "agents" / "b2.yaml").write_text(
        "description: 自动排序\nmodel: {auto: high}\n", encoding="utf-8")
    general_model = db.one("SELECT id FROM models ORDER BY id LIMIT 1")["id"]
    gid = client.post("/api/sessions", json={
        "cwd": str(work), "team": True, "title": "团队", "model_id": general_model,
        "max_steps": 7, "memory": False, "timeout_s": 120,
    }).json()["id"]
    members = {m["agent"]: m for m in client.get(f"/api/sessions/{gid}/team-members").json()["items"]}
    # 通用成员：建群时选的模型/限额/开关都写进它自己的会话
    general = client.get(f"/api/sessions/{members['']['session_id']}").json()
    assert general["model_id"] == general_model and general["agent"] == ""
    assert general["options"]["max_steps"] == 7 and general["options"]["memory"] is False
    assert general["title"] != "团队"  # 群标题不带给成员
    # 成员 agent：YAML 的 model key 在建群时就应用到成员会话
    a1 = client.get(f"/api/sessions/{members['a1']['session_id']}").json()
    assert a1["model_id"] == pinned and a1["auto_order"] is None
    b2 = client.get(f"/api/sessions/{members['b2']['session_id']}").json()
    assert b2["model_id"] is None and b2["auto_order"] == "high"
    # 没有定义 model 的通用成员仍是建群时选的模型
    assert general["model_id"] == general_model


def test_member_round_uses_the_model_its_agent_pinned(client, work):
    """A member round chooses the model its YAML pin names, not the system default."""
    db = client.state.db
    pid = db.one("SELECT provider_id FROM models LIMIT 1")["provider_id"]
    pinned = db.execute(
        "INSERT INTO models(provider_id, model, label, tier, context_window, enabled) "
        "VALUES(?, ?, '', 5, 50000, 1)", (pid, "member-pin")).lastrowid
    (work / ".agents" / "agents" / "a1.yaml").write_text(
        f"description: 钉模型\nmodel: {{pin: 'fake/member-pin'}}\n", encoding="utf-8")
    client.fake.scripts["member-pin"] = [sse("来自钉死模型")]
    gid, members = team(client, work)
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 说句话"}).json()
    task = wait_task(client, sent["task_id"])
    assert task["status"] == "succeeded" and task["result"] == "来自钉死模型"
    assert [r["model"] for r in client.fake.requests] == ["member-pin"]
    assert json.loads(client.state.db.get_task(sent["task_id"])["models"]) == ["fake/member-pin"]


def test_team_session_list_shows_member_working_status(client, work):
    """成员轮在跑时，群这条会话在列表里的 status 是 running，前端才会显示工作中动画。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 1"}}]),
                                sse("a1 收尾")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{sent}").json()["status"] == "running")

    def row_in_list():
        return next(x for x in client.get("/api/sessions").json()["items"] if x["id"] == gid)

    assert row_in_list()["status"] == "running"
    wait_task(client, sent)
    assert row_in_list()["status"] != "running"


def test_team_activity_puts_the_group_first_in_the_session_list(client, work):
    """群活动把群会话顶到会话列表前面（2026-12-27）：群时间线有新消息、成员轮有动静时
    群容器的 updated_at 跟着更新；它此前一直停在建群时间，列表里排不到最前。"""
    gid, _members = team(client, work)
    # 先让一条更新的普通对话排第一
    other = client.post("/api/sessions", json={"cwd": str(work)}).json()
    client.fake.scripts["m"] = [sse("普通回复"), sse("群里回复")]
    got = client.post(f"/api/sessions/{other['id']}/messages", json={"text": "普通对话"}).json()
    wait_task(client, got["task_id"])
    ids = [x["id"] for x in client.get("/api/sessions").json()["items"]]
    assert ids[0] == other["id"]

    def group_row():
        return next(x for x in client.get("/api/sessions").json()["items"] if x["id"] == gid)

    created = group_row()["updated_at"]
    # 人在群里发一条：群会话立刻排到最前面，updated_at 不早于群时间线最后一条
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "群里说话"}).json()["task_id"]
    wait_task(client, sent)
    assert client.get("/api/sessions").json()["items"][0]["id"] == gid
    after = group_row()
    assert after["updated_at"] > created
    assert after["updated_at"] >= timeline(client, gid)[-1]["created_at"]


def test_migration_bumps_stale_team_session_updated_at(tmp_path):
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
        INSERT INTO sessions(id, title, cwd, source, created_at, updated_at)
          VALUES('g1', '群', '/r', 'team', 100, 100);
        INSERT INTO sessions(id, title, cwd, source, created_at, updated_at)
          VALUES('m1', '普通', '/r', 'chat', 100, 100);
        CREATE TABLE team_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'user', speaker TEXT NOT NULL DEFAULT '',
          task_id TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
        INSERT INTO team_messages(group_id, kind, created_at) VALUES('g1', 'user', 150);
    """)
    con.close()
    db = Database(path)
    assert db.one("SELECT updated_at FROM sessions WHERE id = 'g1'")["updated_at"] == 150
    assert db.one("SELECT updated_at FROM sessions WHERE id = 'm1'")["updated_at"] == 100
    db.close()


def test_team_message_runs_in_the_general_member_and_the_reply_flows_back(client, work):
    """票 03 的主链路：无有效点名（含无效 @）的消息投给通用成员会话跑一轮，
    轮次终态的最终回复写回群时间线；@ 原样保留不剔除。
    多成员群的有效点名路由与接力由票 04 的用例覆盖。"""
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    general = next(m for m in members if m["agent"] == "")
    sent = client.post(f"/api/sessions/{gid}/messages",
                       json={"text": "@broken 你好 @nobody"}).json()
    assert sent["is_team"] is True
    assert sent["task_id"].startswith("rcpt_")  # 真实回执（路由在服务端，响应不再带 mentions）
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
    assert items[0]["kind"] == "user" and items[0]["text"] == "@broken 你好 @nobody" and items[0]["speaker"] == ""
    reply = items[1]
    assert reply["kind"] == "reply" and reply["speaker"] == ""  # 通用成员 speaker=''
    assert reply["task_id"] == sent["task_id"] and reply["text"] == "hi there"
    # 一行信息（耗时/模型/工具数）来自任务行
    assert reply["task"]["finished_at"] and reply["task"]["started_at"]
    assert reply["task"]["tool_calls"] == 0 and reply["task"]["models"]
    # 增量拉取的游标照旧
    assert client.get(f"/api/sessions/{gid}/team-messages?after={reply['id']}").json()["items"] == []
    # 有效成员本轮不动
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
    assert [m["agent"] for m in members_after][:3] == ["", "a1", "b2"]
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


# -- 票 04：点名与接力 -------------------------------------------------------

def team(client, work):
    gid = client.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    return gid, {m["agent"]: m for m in members}


def model_requests(fake, needle):
    """FakeLLM 收到的、本轮 user 消息里带 needle 的请求（按调用顺序）。"""
    return [r for r in fake.requests if any(
        m.get("role") == "user" and needle in str(m.get("content")) for m in r["messages"])]


def test_parse_mentions_start_whitespace_dedup_and_invalid(tmp_path):
    """正则 (?:^|\\s)@([^\\s@]+)；只认成员名与 @main；按出现顺序去重，文本不改。"""
    from mrouteagent.tasks import parse_mentions

    members = [{"agent": ""}, {"agent": "a1"}, {"agent": "b2"}]
    assert parse_mentions("@a1 看看 @b2 再 @a1", members) == ["a1", "b2"]
    assert parse_mentions("先看 @main 再看 @b2", members) == ["", "b2"]
    assert parse_mentions("@a1 @b2", members) == ["a1", "b2"]
    assert parse_mentions("@b2\n@main", members) == ["b2", ""]
    # ADR 0124：中文/标点后的 @ 也算；邮箱仍不算
    assert parse_mentions("做完了，@b2 请复核", members) == ["b2"]
    assert parse_mentions("请@b2 帮忙", members) == ["b2"]
    # 无效点名、邮箱、空白后紧跟的标点都不是名字；原文本由路由侧原样保存
    assert parse_mentions("@nobody @bad x@a1 @a1!", members) == []
    assert parse_mentions("hello", members) == []
    assert parse_mentions(None, members) == []

    # agent YAML 的 name（显示名）单段可点名；原 agent 名仍可点名；带空格的不算
    named = [{"agent": ""}, {"agent": "a1", "display_name": "数据分析师"},
             {"agent": "b2", "display_name": "b 2"}]
    assert parse_mentions("@数据分析师 看 @b2", named) == ["a1", "b2"]
    assert parse_mentions("@a1 看", named) == ["a1"]
    assert parse_mentions("@main 看", named) == [""]
    assert parse_mentions("@b2 @b 2", named) == ["b2"]


def test_one_valid_mention_routes_only_to_that_member(client, work):
    gid, members = team(client, work)
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 请你看"} ).json()
    assert sent["is_team"] is True
    task = wait_task(client, sent["task_id"])
    assert task["session_id"] == members["a1"]["session_id"]
    assert client.get(f"/api/sessions/{members['']['session_id']}").json()["tasks"] == []
    items = timeline(client, gid)
    assert [i["speaker"] for i in items] == ["", "a1"]
    assert items[0]["text"] == "@a1 请你看"  # @ 原样保留
    assert client.state.db.team_jobs_for_group(gid) == []  # 单点名不建 job


def test_all_invalid_or_no_mention_goes_to_general(client, work):
    gid, members = team(client, work)
    for text in ("没有点名", "@nobody 你好", "mail@example.com", "@broken 坏掉"):
        sent = client.post(f"/api/sessions/{gid}/messages", json={"text": text}).json()
        assert sent["is_team"] is True
        assert wait_task(client, sent["task_id"])["session_id"] == members[""]["session_id"]
    assert client.state.db.team_jobs_for_group(gid) == []


def test_at_main_routes_to_general_member(client, work):
    gid, members = team(client, work)
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@main 你来处理"}).json()
    assert sent["is_team"] is True
    task = wait_task(client, sent["task_id"])
    assert task["session_id"] == members[""]["session_id"]
    assert timeline(client, gid)[1]["speaker"] == ""


def test_relay_runs_in_mention_order_and_next_sees_previous_reply(client, work):
    """多个 @ 按出现顺序接力；后一位的 user 消息含前一位最终回复，不含 notice。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("A1 的结论"), sse("B2 的结论")]
    sent = client.post(f"/api/sessions/{gid}/messages",
                       json={"text": "@a1 先做 @b2 接着做 @a1 不用两次"}).json()
    assert sent["is_team"] is True
    first = wait_task(client, sent["task_id"])
    assert first["session_id"] == members["a1"]["session_id"] and first["result"] == "A1 的结论"
    # 第二轮由监听器写出 A1 回复后自动投出
    wait_for(lambda: len(timeline(client, gid)) == 3)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [("user", ""), ("reply", "a1"), ("reply", "b2")]
    second_task_id = items[2]["task_id"]
    second = wait_task(client, second_task_id)
    assert second["session_id"] == members["b2"]["session_id"] and second["result"] == "B2 的结论"
    # ADR 0122：群上下文是写进 B2 会话历史的一条广播消息，不再是每轮临时拼的注入文本。
    # B2 的广播只含 A1 的回复（当前群消息本身就是本轮指令，不重复广播）。
    reqs = model_requests(client.fake, "【群聊上下文·广播】")
    assert len(reqs) == 1  # A1 是第一位，没有更早的群行；B2 才收到广播
    texts = [m["content"] for m in reqs[-1]["messages"] if m.get("role") == "user"]
    assert any("[成员 a1] A1 的结论" in t for t in texts)
    assert texts[-1] == "@a1 先做 @b2 接着做 @a1 不用两次"  # 指令原文，@ 保留且不带注入前缀
    assert not any("B2 的结论" in t for t in texts)
    saved = json.loads(client.state.db.get_session(members["b2"]["session_id"])["messages"])
    broadcast = [m for m in saved if m.get("_team_broadcast")]
    text = "\n".join(m["content"] for m in broadcast)
    assert "[成员 a1] A1 的结论" in text
    assert len(broadcast) == 2  # 用户消息一落群广播一次，上一位回复落库后再广播一次；不重播
    assert client.state.db.get_task(second_task_id)["instruction"] == "@a1 先做 @b2 接着做 @a1 不用两次"
    # job 已派完即删
    assert client.state.db.team_jobs_for_group(gid) == []
    # 已见游标：只前进不后退；空闲成员在别人回复后也会收到广播，游标随之推到末尾。
    assert client.state.db.get_session(members["a1"]["session_id"])["team_seen"] >= items[0]["id"]
    assert client.state.db.get_session(members["b2"]["session_id"])["team_seen"] >= items[1]["id"]


def test_relay_continues_after_a_failed_member(client, work):
    """接力中失败：群里该成员位置有错误气泡，后面的成员照常收到指令。"""
    client.state.db.set_setting("cooldown_s", 0)  # 冷却立即结束：b2 的轮还能拿到模型
    gid, members = team(client, work)
    # HTTP 500 → 不可重试：立即冷却并轮换；只有一个模型 → 本轮失败。
    # cooldown_s=0 让冷却立刻结束；计数器让 500 只发生在 a1 的那次调用上。
    def boom_once(_body):
        if boom_once.n <= 1:
            boom_once.n += 1
            return httpx.Response(500, json={"error": {"type": "server_error", "message": "boom"}})
        return sse("hi there")
    boom_once.n = 0
    client.fake.scripts["m"] = [boom_once]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 先失败 @b2 再答"}).json()
    first = wait_task(client, sent["task_id"])
    assert first["status"] == "failed"
    wait_for(lambda: len(timeline(client, gid)) == 3)
    items = timeline(client, gid)
    print("TIMELINE:", [(i["kind"], i["speaker"], i["text"][:160]) for i in items])
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("notice", "a1"), ("reply", "b2")]
    assert "boom" in items[1]["text"]
    second = wait_task(client, items[2]["task_id"])
    assert second["session_id"] == members["b2"]["session_id"] and second["result"] == "hi there"
    # ADR 0122：失败提示也广播给下一位，接力没有因此停下。当前指令仍是最后一条。
    reqs = model_requests(client.fake, "【群聊上下文·广播】")
    texts = [m["content"] for m in reqs[-1]["messages"] if m.get("role") == "user"]
    assert any("的提示" in t and "boom" in t for t in texts)
    assert texts[-1] == "@a1 先失败 @b2 再答"
    assert client.state.db.team_jobs_for_group(gid) == []


def test_relay_continues_after_over_limit_conclusion(client, work):
    """超限有部分结论：群里是 a1 的 reply，接力照走，下一位的增量带结论。"""
    client.state.db.set_setting("chat_timeout_s", 1)  # a1 的轮用慢工具触发时限（秒取整数）
    gid, members = team(client, work)
    client.fake.scripts["m"] = [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 3"}}]),
        sse("A1 的部分结论"), sse("B2 完成")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 深挖 @b2 收尾"}).json()
    first = wait_task(client, sent["task_id"])
    print("FIRST:", first["status"], repr(first["result"])[:80], repr(first.get("error"))[:120])
    assert first["status"] == "over_limit" and first["result"] == "A1 的部分结论"
    wait_for(lambda: len(timeline(client, gid)) == 3)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [("user", ""), ("reply", "a1"), ("reply", "b2")]
    assert wait_task(client, items[2]["task_id"])["session_id"] == members["b2"]["session_id"]
    reqs = model_requests(client.fake, "【群聊上下文·广播】")
    texts = [m["content"] for m in reqs[-1]["messages"] if m.get("role") == "user"]
    assert reqs and any("A1 的部分结论" in t for t in texts)


def test_broadcast_has_a_budget_and_truncates_from_the_oldest(client, work, monkeypatch):
    """广播超过字符预算时从最旧的行丢，并注明省略；最近的一定保留。"""
    from mrouteagent import tasks

    monkeypatch.setattr(tasks, "TEAM_BROADCAST_LIMIT", 200)
    gid, members = team(client, work)
    # 老消息先落群时间线并回复，最后一条带两个点名触发接力
    long_old = "旧" * 100
    old = client.post(f"/api/sessions/{gid}/messages", json={"text": long_old}).json()
    wait_task(client, old["task_id"])
    for i in range(3):
        sent = client.post(f"/api/sessions/{gid}/messages",
                           json={"text": f"中间第 {i} 条 " + "甲" * 80}).json()
        wait_task(client, sent["task_id"])
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 现在 @b2 接手"}).json()
    wait_task(client, sent["task_id"])
    wait_for(lambda: len(timeline(client, gid)) == 11)  # 5×(user+reply)+B2 的回复
    wait_task(client, timeline(client, gid)[-1]["task_id"])
    # 预算作用于一份广播增量：直接取一份覆盖全程的增量，验证从最旧丢。
    payload = client.state.db.team_broadcast(gid, 0)
    text = payload["text"]
    assert "更早的群聊消息已省略" in text
    assert long_old not in text  # 最旧的那条先被丢
    assert "B2" not in text
    assert "中间第" in text  # 最近的仍在


def test_team_jobs_are_removed_with_the_group(client, work):
    gid, _ = team(client, work)
    client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 还没轮到 @b2"})
    # 留一个未完成 job：不让第一轮结束也能看到表里的行随群清理
    client.delete(f"/api/sessions/{gid}")
    client.delete(f"/api/trash/{gid}")
    rows = client.state.db.all("SELECT * FROM team_jobs WHERE group_id = ?", (gid,))
    assert rows == []


def test_migration_adds_team_seen_and_jobs_to_an_old_database(tmp_path):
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
    assert "team_seen" in cols
    job_cols = [r["name"] for r in db.all("PRAGMA table_info(team_jobs)")]
    assert {"id", "group_id", "message_id", "mentions", "position", "receipts", "created_at"} <= set(job_cols)
    sum_cols = [r["name"] for r in db.all("PRAGMA table_info(team_summaries)")]
    assert {"group_id", "through_id", "count", "text", "created_at"} <= set(sum_cols)
    db.close()


def test_legacy_team_context_meta_is_ignored(tmp_path):
    """ADR 0122：旧的 team_context meta 不再拼进 user 消息，坏 JSON 也无害。"""
    from mrouteagent.agent import Agent
    from mrouteagent.db import Database
    from mrouteagent.scheduler import Scheduler

    db = Database(tmp_path / "meta.db")
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    agent = Agent(db, Scheduler(db, __import__("random").Random(0)), None, fake.client())
    sid = __import__("uuid").uuid4().hex
    db.insert_session(sid, str(tmp_path), "chat")
    from mrouteagent.tasks import TaskManager

    tm = TaskManager(db, agent)

    async def run():
        tid = tm.send(sid, "原指令", meta={"team_context": "群聊上下文：[成员 a1] 回答\n",
                                          "team_seen": 3, "team_message_id": 4})
        await __import__("asyncio").sleep(0.3)
        return tid

    tid = __import__("asyncio").run(run())
    assert db.get_task(tid)["status"] == "succeeded"
    sent = [m for m in fake.requests[-1]["messages"] if m.get("role") == "user"]
    assert sent and sent[-1]["content"] == "原指令"
    saved = json.loads(db.get_session(sid)["messages"])
    assert saved[-1]["content"] == "ok"
    assert db.get_task(tid)["instruction"] == "原指令"
    db.close()


# -- 票 08：回送投递规则 ------------------------------------------------------

async def _team_manager(db, tmp_path):
    """自建 TaskManager 的最小群：一条群容器 + 一条通用成员会话。"""
    from mrouteagent.agent import Agent
    from mrouteagent.scheduler import Scheduler
    from mrouteagent.tasks import TaskManager

    add_model(db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))
    from mrouteagent.tasks import team_timeline_listener
    tm.listeners.append(team_timeline_listener(db, tm))  # app.py 的 State 才挂，这里手动补
    await tm.start()
    gid = tm.create_session(str(tmp_path), source="team", title="👥 agent团队")
    general = tm.create_session(str(tmp_path))
    db.update_session(general, agent="", team_id=gid)
    return tm, gid, general, fake


async def test_schedule_fire_delivers_to_the_team(db, tmp_path):
    """定时任务到期：投给群容器 = 落群时间线 + 通用成员创建轮次 + 回复回流。"""
    import random

    from mrouteagent.schedules import fire_due

    tm, gid, general, fake = await _team_manager(db, tmp_path)
    try:
        now = time.time()
        db.execute(
            "INSERT INTO schedules(id, session_id, prompt, kind, cron, interval_s, enabled, next_run, created_at) "
            "VALUES('sch_t', ?, '到点了检查一下', 'once', '', NULL, 1, ?, ?)", (gid, now - 1, now))
        fired = fire_due(db, tm.send)
        assert fired == ["sch_t"]
        for _ in range(300):
            if len(db.list_team_messages(gid)) == 2:
                break
            await asyncio.sleep(0.02)
        items = db.list_team_messages(gid)
        assert items[0]["kind"] == "user" and "到点了检查一下" in items[0]["text"]
        assert items[1]["kind"] == "reply" and items[1]["speaker"] == ""
        task = await tm.wait(items[1]["task_id"], 10)
        assert task["session_id"] == general
    finally:
        await tm.stop()


async def test_bgshell_delivery_lands_in_the_team(db, tmp_path, monkeypatch):
    """exec_run_then / 后台命令跑完：回送投给群容器走同一条群投递路径。"""
    import random

    from mrouteagent.agent import Agent
    from mrouteagent.scheduler import Scheduler
    from mrouteagent.tasks import TaskManager
    from mrouteagent.tools import bgshell

    add_model(db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))
    from mrouteagent.tasks import team_timeline_listener
    tm.listeners.append(team_timeline_listener(db, tm))  # app.py 的 State 才挂，这里手动补
    await tm.start()
    try:
        monkeypatch.setattr(bgshell, "deliver", tm.send)
        gid = tm.create_session(str(tmp_path), source="team", title="👥 agent团队")
        general = tm.create_session(str(tmp_path))
        db.update_session(general, agent="", team_id=gid)

        class Entry:
            id = "exec_1"
            session_id = gid
            continue_with = "把结果告诉群里"
            delivered = False
            ended_at = time.time()

            class out:
                total = 10
                tail = "hello-exec"
                path = None

            def peek(self):
                return "hello-exec"

            def code(self):
                return "exited 0"

        bgshell._deliver(Entry())
        for _ in range(300):
            if len(db.list_team_messages(gid)) == 2:
                break
            await asyncio.sleep(0.02)
        items = db.list_team_messages(gid)
        assert items[0]["kind"] == "user" and "exec_1" in items[0]["text"] and "hello-exec" in items[0]["text"]
        assert items[1]["kind"] == "reply" and items[1]["speaker"] == ""
        task = await tm.wait(items[1]["task_id"], 10)
        assert task["session_id"] == general
    finally:
        await tm.stop()


# -- 票 05：群聊实时流（真 socket 才能读无尽 SSE；TestClient 会攒整包挂住） --------

@pytest.fixture
def team_server(tmp_path):
    """真 HTTP 服务器上的群：返回 (httpx 客户端, state, 群id, FakeLLM)。"""
    import socket
    import threading

    import uvicorn

    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": []})
    state.agent.http = fake.client()
    # 一个项目 agent（a1），建群时拉进成员清单；.git 让 cwd 上溯停在 tmp_path
    (tmp_path / ".git").mkdir()
    agents_dir = tmp_path / ".agents" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "a1.yaml").write_text("description: 测试\n", encoding="utf-8")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1",
                                           port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "the test server did not start"
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10,
                          headers=headers, trust_env=False) as api:
            work = tmp_path / "w"
            work.mkdir()
            gid = api.post("/api/sessions", json={"cwd": str(work), "team": True}).json()["id"]
            yield api, state, gid, fake
    finally:
        server.should_exit = True
        thread.join(10)


def _read_sse(stream, want=None, until=None, max_events=300):
    """读 SSE 的 data 行（json），want 按条数、until 按谓词停；带保底上限。"""
    got = []
    for line in stream.iter_lines():
        if not line.startswith("data: "):
            continue
        ev = json.loads(line[6:])
        got.append(ev)
        if until is not None and until(got):
            break
        if want is not None and len(got) >= want:
            break
        if len(got) >= max_events:
            break
    return got


def test_team_stream_backlog_caught_up_cursor_and_404(team_server, tmp_path):
    api, state, gid, fake = team_server
    # 空群：team_state（全员空闲）+ caught_up
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        got = _read_sse(r, want=2)
    assert got[0]["type"] == "team_state"
    assert all(m["task"] is None for m in got[0]["data"]["members"])
    assert got[1]["type"] == "caught_up"
    # 发一条消息：user 行落库；新连接的 backlog 带这行；after 游标跳过它
    api.post(f"/api/sessions/{gid}/messages", json={"text": "第一"})
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        got = _read_sse(r, until=lambda g: g and g[-1]["type"] == "caught_up")
    rows = [g for g in got if g["type"] == "team_message"]
    # 脚本为空 → 轮次失败 → user 行后跟着一条 notice 行（两行都实时进了 backlog）
    assert [r["data"]["kind"] for r in rows] == ["user", "notice"]
    assert rows[0]["data"]["text"] == "第一"
    last_id = rows[-1]["id"]
    with api.stream("GET", f"/api/sessions/{gid}/team-stream", params={"after": last_id}) as r:
        got = _read_sse(r, until=lambda g: g and g[-1]["type"] == "caught_up")
    assert [g["type"] for g in got if g["type"] != "team_state"] == ["caught_up"]
    # 非群会话 404
    sid = api.post("/api/sessions", json={"cwd": str(tmp_path / "w")}).json()["id"]
    assert api.get(f"/api/sessions/{sid}/team-stream").status_code == 404


def test_team_stream_realtime_pushes_reply_and_running_state(team_server, tmp_path):
    api, state, gid, fake = team_server
    members = api.get(f"/api/sessions/{gid}/team-members").json()["items"]
    print("MEMBERS:", members)
    a1_sid = next(m["session_id"] for m in members if m["agent"] == "a1")
    # 脚本：a1 第一调用发工具睡 2 秒（读流期间它在跑）；通用成员的轮立即完成；
    # a1 收尾、其余重复。注意先发消息再换脚本不行：脚本要在轮开始前就位。
    fake.scripts["m"] = [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 2"}}]),
        sse("通用成员秒回"),
        sse("a1 收尾"),
    ]
    sent = api.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"}).json()
    api.post(f"/api/sessions/{gid}/messages", json={"text": "你先答"})
    # 同一条连接上等实时推送：a1 的运行快照 → a1 的回复行 → 回复后全员空闲
    seen = {}
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        got = _read_sse(r, until=lambda g: seen_all(g, seen) or len(g) > 120)
    # 运行中：a1 有 task 且 running（sleep 2 的窗口内读流必然命中至少一次）
    runs = [g for g in got if g["type"] == "team_state"
            and any(m["session_id"] == a1_sid and m["task"] and m["task"]["status"] == "running"
                    for m in g["data"]["members"])]
    assert runs, "a1 的运行状态没有实时推出来"
    a1_snap = next(m for m in runs[0]["data"]["members"] if m["session_id"] == a1_sid)
    started = a1_snap["task"].get("started_at") or a1_snap["task"]["created_at"]
    assert started > 0
    # 实时推了 reply 行（不靠重连）
    replies = [g for g in got if g["type"] == "team_message" and g["data"]["kind"] == "reply"]
    speakers = {rep["data"]["speaker"] for rep in replies}
    assert speakers == {"", "a1"}
    texts = [rep["data"]["text"] for rep in replies]
    assert "通用成员秒回" in texts and "a1 收尾" in texts
    # 末态：全员空闲
    finals = [g for g in got if g["type"] == "team_state"]
    assert finals and all(m["task"] is None for m in finals[-1]["data"]["members"])


def seen_all(g, seen):
    """两条 reply 都见到即停（通用成员 + a1）。"""
    texts = [e["data"]["text"] for e in g if e["type"] == "team_message" and e["data"]["kind"] == "reply"]
    return "通用成员秒回" in texts and "a1 收尾" in texts


# -- 票 06：停止与队列控制 ---------------------------------------------------

SLOW_TOOL = {"name": "bash", "arguments": {"command": "touch started; sleep 30"}}


def queue_items(client, gid):
    r = client.get(f"/api/sessions/{gid}/team-queue")
    assert r.status_code == 200
    return r.json()["items"]


def _slow_thinking_stream(reasoning, content, delay=1.5):
    """先流出一段思考，停一会儿再给最终回复：留出新连接补发快照的窗口。"""
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            first = json.dumps({"choices": [{"delta": {"reasoning_content": reasoning}}]},
                               ensure_ascii=False)
            yield f"data: {first}\n\n".encode()
            await asyncio.sleep(delay)
            last = json.dumps({"choices": [{"delta": {"content": content}}]}, ensure_ascii=False)
            yield f"data: {last}\n\n".encode()
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    return httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"})


def test_streams_replay_running_turn_text_after_caught_up(team_server):
    """进入成员详情/重连群流时，正在跑的轮已思考出的文字在 caught_up 后补发。"""
    api, state, gid, fake = team_server
    members = api.get(f"/api/sessions/{gid}/team-members").json()["items"]
    a1_sid = next(m["session_id"] for m in members if m["agent"] == "a1")
    fake.scripts["m"] = [_slow_thinking_stream("先想好的", "答案", 1.5)]
    sent = api.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 想想"}).json()["task_id"]
    deadline = time.time() + 5
    while time.time() < deadline:
        tail = state.tasks.live_stream(sent)
        if tail and tail["reasoning"] == "先想好的":
            break
        time.sleep(0.02)
    assert state.tasks.live_stream(sent) == {"content": "", "reasoning": "先想好的"}

    def has_reasoning(events):
        return any(e.get("type") == "delta" and e.get("data", {}).get("kind") == "reasoning"
                   for e in events)

    # 成员会话流：成员详情走的就是 /sessions/{member}/stream
    with api.stream("GET", f"/api/sessions/{a1_sid}/stream") as r:
        got = _read_sse(r, until=has_reasoning)
    caught = next(i for i, e in enumerate(got) if e["type"] == "caught_up")
    after = [e for e in got[caught + 1:] if e["type"] == "delta"]
    assert [e["data"]["kind"] for e in after] == ["reset", "reasoning"]
    assert after[1]["task_id"] == sent and after[1]["session_id"] == a1_sid
    assert after[1]["data"]["text"] == "先想好的"

    # 群流（回到群/刷新群页）：同样补发在跑成员的流式尾巴
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        got = _read_sse(r, until=has_reasoning)
    caught = next(i for i, e in enumerate(got) if e["type"] == "caught_up")
    ev = next(e for e in got[caught + 1:] if e.get("type") == "delta"
              and e.get("data", {}).get("kind") == "reasoning")
    assert ev["task_id"] == sent and ev["session_id"] == a1_sid
    assert ev["data"]["text"] == "先想好的"

    task = wait_task(api, sent)
    assert task["status"] == "succeeded" and task["result"] == "答案"
    assert state.tasks.live_stream(sent) is None


def test_team_stream_pushes_pending_queue_and_withdrawal(team_server):
    """待处理列表跟群事件流走：新消息进队列、撤回后实时从队列消失。"""
    api, state, gid, fake = team_server
    fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("不该出现")]
    sent = api.post(f"/api/sessions/{gid}/messages",
                    json={"text": "@a1 慢慢做"}).json()["task_id"]
    for _ in range(200):
        if api.get(f"/api/tasks/{sent}").json()["status"] == "running":
            break
        time.sleep(0.05)
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        # 一条连接读到底：caught_up 之后在同一条连接里撤回，再看实时推送。
        backlog, live, mid = [], [], None
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            (backlog if mid is None else live).append(ev)
            if ev["type"] == "caught_up" and mid is None:
                states = [e for e in backlog if e["type"] == "team_state"]
                assert states and states[-1]["data"]["queue"][0]["mentions"] == ["a1"]
                mid = next(e["data"]["id"] for e in backlog
                           if e["type"] == "team_message" and e["data"]["kind"] == "user")
                assert api.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").json()["ok"]
            if mid is not None and ev["type"] == "team_state" and not ev["data"].get("queue"):
                break
        assert any(e["type"] == "team_message" and e["data"].get("id") == mid
                   and e["data"].get("deleted") for e in live)
        assert not any(e["type"] == "team_message" and e["data"].get("withdrawn") for e in live)
        # 删除标记不是存储行：传输层 id 为 None，否则客户端游标同 id 去重会把它丢掉
        deletes = [e for e in live if e["type"] == "team_message"
                   and e["data"].get("id") == mid and e["data"].get("deleted")]
        assert deletes and all(e.get("id") is None for e in deletes)
        assert any(e["type"] == "team_state" and not e["data"].get("queue") for e in live)
    assert api.get(f"/api/sessions/{gid}/team-messages").json()["items"] == []


def test_team_stop_cancels_running_turns_withdraws_queued_and_clears_jobs(client, work):
    """群顶停止：每个在跑成员轮按取消收尾并写 notice，全部排队轮撤回，job 清空。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("不该出现的收尾")]
    first = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@a1 慢慢做 @b2 接着做"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{first}").json()["status"] == "running")
    wait_for(lambda: (work / "started").exists())
    second = client.post(f"/api/sessions/{gid}/messages",
                         json={"text": "@a1 排队的一条 @b2 后面"}).json()["task_id"]
    wait_for(lambda: len(timeline(client, gid)) == 2)
    mids = [r["id"] for r in timeline(client, gid) if r["kind"] == "user"]
    queued = [t["id"] for t in client.state.db.team_tasks_for_message(gid, mids[1])]
    assert len(queued) == 1
    before = queue_items(client, gid)
    assert [r["id"] for r in before] == mids
    assert before[0]["mentions"] == ["a1", "b2"] and before[1]["status"] == "queued"
    assert len(client.state.db.team_jobs_for_group(gid)) == 2

    result = client.post(f"/api/sessions/{gid}/team-stop").json()
    assert result["cancelled"] >= 1 and result["withdrawn"] == 1 and result["jobs_removed"] == 2
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid))
    assert client.get(f"/api/tasks/{first}").json()["status"] == "cancelled"
    assert client.get(f"/api/tasks/{queued[0]}").status_code == 404
    assert client.state.db.team_jobs_for_group(gid) == []
    assert queue_items(client, gid) == []
    # 被取消的轮由监听器照常写 notice，群视图保留这个位置的错误气泡
    wait_for(lambda: any(r["kind"] == "notice" and r["task_id"] == first
                         for r in timeline(client, gid)))
    notice = next(r for r in timeline(client, gid) if r["task_id"] == first and r["kind"] == "notice")
    assert notice["speaker"] == "a1" and notice["text"]
    assert client.get(f"/api/sessions/{members['b2']['session_id']}").json()["tasks"] == []


def test_team_stop_leaves_ordinary_conversations_alone(client, work):
    """群停止不回归：普通会话的轮不受影响，既有 /tasks/{id}/cancel 照旧可用。"""
    gid, _ = team(client, work)
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse(tool_calls=[SLOW_TOOL]),
                                sse("收尾")]
    plain = client.post(f"/api/sessions/{sid}/messages", json={"text": "普通的一条"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{plain}").json()["status"] == "running")
    wait_for(lambda: (work / "started").exists())
    group = client.post(f"/api/sessions/{gid}/messages", json={"text": "群里的一条"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{group}").json()["status"] in ("running", "queued"))
    result = client.post(f"/api/sessions/{gid}/team-stop").json()
    assert result["cancelled"] + result["withdrawn"] == 1
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid))
    assert client.get(f"/api/tasks/{plain}").json()["status"] == "running"
    assert client.post(f"/api/sessions/{sid}/team-stop").status_code == 404
    assert client.post(f"/api/tasks/{plain}/cancel").json() == {"ok": True}
    assert wait_task(client, plain)["status"] == "cancelled"
    stopped = client.get(f"/api/tasks/{group}")
    assert stopped.status_code == 404 or stopped.json()["status"] == "cancelled"


def test_withdraw_team_message_stops_its_turns_and_never_relays(client, work):
    """撤回已发出的群消息：删行，在跑轮取消但终态不补写 notice，排队轮撤回、job 删除。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("不该接力")]
    sent = client.post(f"/api/sessions/{gid}/messages",
                       json={"text": "@a1 慢 @b2 接力"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{sent}").json()["status"] == "running")
    wait_for(lambda: (work / "started").exists())
    mid = timeline(client, gid)[0]["id"]
    assert queue_items(client, gid)[0]["mentions"] == ["a1", "b2"]

    result = client.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").json()
    assert result["ok"] and result["deleted"] is True
    assert result["cancelled"] == 1 and result["jobs_removed"] == 1
    assert result["deleted_ids"] == [mid]
    assert client.state.db.team_jobs_for_group(gid) == []
    assert client.state.db.team_message(gid, mid) is None
    assert timeline(client, gid) == []
    assert queue_items(client, gid) == []
    assert wait_task(client, sent)["status"] == "cancelled"
    time.sleep(0.2)
    # 锚点守卫：被取消的轮终态不再往群里补写孤儿 notice
    assert timeline(client, gid) == []
    assert client.get(f"/api/sessions/{members['b2']['session_id']}").json()["tasks"] == []
    # 撤回的行不再进后续成员的群增量
    assert "@a1 慢 @b2 接力" not in client.state.db.team_context(gid, 0)[0]
    assert client.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").status_code == 404
    assert client.post(f"/api/sessions/{gid}/team-messages/99999/withdraw").status_code == 404


def test_withdraw_finished_message_removes_thread_and_keeps_others(client, work):
    """撤回已跑完的消息：用户行与它直接派生的回复一起删，其它消息及其回复不动。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("先撤回的回复"), sse("留下的回复")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "先撤回的一条"}).json()
    assert wait_task(client, first["task_id"])["status"] == "succeeded"
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 留下的一条"}).json()
    assert wait_task(client, second["task_id"])["status"] == "succeeded"
    items = timeline(client, gid)
    assert [(r["kind"], r["text"]) for r in items] == [
        ("user", "先撤回的一条"), ("reply", "先撤回的回复"),
        ("user", "@a1 留下的一条"), ("reply", "留下的回复")]
    mid, reply_mid = items[0]["id"], items[1]["id"]

    result = client.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").json()
    assert result["ok"] and result["deleted"] is True
    assert result["deleted_ids"] == [mid, reply_mid]
    kept = [items[2]["id"], items[3]["id"]]
    assert [r["id"] for r in timeline(client, gid)] == kept
    assert client.state.db.team_message(gid, mid) is None
    assert client.state.db.team_message(gid, reply_mid) is None
    # 刷新 / 另一条连接的快照同样不含被删行
    assert [r["id"] for r in client.get(f"/api/sessions/{gid}/team-messages").json()["items"]] == kept
    # 重复撤回 / 不存在的 id 统一 404
    assert client.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").status_code == 404
    assert client.post(f"/api/sessions/{gid}/team-messages/{reply_mid}/withdraw").status_code == 404


def test_withdraw_anchor_guard_blocks_reply_anchored_relay(client, work):
    """锚点是 reply 行的二次接力轮：上一条 reply 被撤回删掉后，该轮结束也不写群行。"""
    gid, members = team(client, work)
    short_tool = {"name": "bash", "arguments": {"command": "sleep 1"}}
    client.fake.scripts["m"] = [sse("@b2 复核"), sse(tool_calls=[short_tool]), sse("不该出现")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 发起"}).json()["task_id"]
    wait_task(client, sent)
    wait_for(lambda: any(r["kind"] == "reply" and r["speaker"] == "a1"
                         for r in timeline(client, gid)))
    items = timeline(client, gid)
    user_mid, reply_mid = items[0]["id"], items[1]["id"]
    b2_sid = members["b2"]["session_id"]
    wait_for(lambda: any(t["status"] == "running"
                         for t in client.get(f"/api/sessions/{b2_sid}").json()["tasks"]))
    b2_task = next(t["id"] for t in client.get(f"/api/sessions/{b2_sid}").json()["tasks"]
                   if t["status"] == "running")

    result = client.post(f"/api/sessions/{gid}/team-messages/{user_mid}/withdraw").json()
    assert result["deleted_ids"] == [user_mid, reply_mid]
    assert [r["id"] for r in timeline(client, gid)] == []
    assert wait_task(client, b2_task, timeout=15)["status"] == "succeeded"
    time.sleep(0.2)
    assert timeline(client, gid) == []



def test_withdraw_unsent_queued_message_removes_it_from_timeline(client, work):
    """撤回还没发出的排队消息（成员在干活时排队的）：直接删掉时间线行，不留「已撤回」占位。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("不该出现")]
    first = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@a1 慢慢做"}).json()["task_id"]
    wait_for(lambda: (work / "started").exists())
    second = client.post(f"/api/sessions/{gid}/messages",
                         json={"text": "@a1 还没轮到你"}).json()["task_id"]
    wait_for(lambda: len(timeline(client, gid)) == 2)
    rows = timeline(client, gid)
    first_mid, queued_mid = rows[0]["id"], rows[1]["id"]
    assert client.get(f"/api/tasks/{second}").json()["status"] == "queued"

    result = client.post(f"/api/sessions/{gid}/team-messages/{queued_mid}/withdraw").json()
    assert result["ok"] and result["deleted"] is True and result["withdrawn"] == 1
    assert [r["id"] for r in timeline(client, gid)] == [first_mid]
    assert client.state.db.team_message(gid, queued_mid) is None
    assert client.get(f"/api/tasks/{second}").status_code == 404
    assert "还没轮到你" not in client.state.db.team_context(gid, 0)[0]
    assert [r["id"] for r in queue_items(client, gid)] == [first_mid]
    assert client.post(f"/api/sessions/{gid}/team-messages/{queued_mid}/withdraw").status_code == 404


def test_team_stream_pushes_deleted_for_unsent_withdraw(team_server):
    """没发出就撤回的排队消息：事件流推删除标记（不是 withdrawn 行），排队列表跟着消失。"""
    api, state, gid, fake = team_server
    fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("不该出现")]
    first = api.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"}).json()["task_id"]
    for _ in range(200):
        if api.get(f"/api/tasks/{first}").json()["status"] == "running":
            break
        time.sleep(0.05)
    api.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 排着的一条"})
    wait_for(lambda: len([r for r in api.get(f"/api/sessions/{gid}/team-messages").json()["items"]
                          if r["kind"] == "user"]) == 2)
    rows = api.get(f"/api/sessions/{gid}/team-messages").json()["items"]
    first_mid = next(r["id"] for r in rows if r["kind"] == "user")
    mid = [r["id"] for r in rows if r["kind"] == "user"][1]
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        live, after = [], False
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            if after:
                live.append(ev)
            if ev["type"] == "caught_up" and not after:
                after = True
                assert api.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").json()["deleted"] is True
            if after and any(e["type"] == "team_message" and e["data"].get("deleted")
                             and e["data"].get("id") == mid for e in live):
                break
        assert any(e["type"] == "team_message" and e["data"].get("id") == mid
                   and e["data"].get("deleted") for e in live)
        assert not any(e["type"] == "team_message" and e["data"].get("id") == mid
                       and e["data"].get("withdrawn") for e in live)
        deletes = [e for e in live if e["type"] == "team_message"
                   and e["data"].get("id") == mid and e["data"].get("deleted")]
        assert deletes and all(e.get("id") is None for e in deletes)
        states = [e for e in live if e["type"] == "team_state"]
        assert states and [x["id"] for x in states[-1]["data"]["queue"]] == [first_mid]
    assert [r["id"] for r in api.get(f"/api/sessions/{gid}/team-messages").json()["items"]] == [first_mid]


def test_interject_team_message_stops_the_head_and_starts_that_message(client, work):
    """立即插话：沿用 ADR 0036，停当前成员轮并让被插话的群消息马开跑。"""
    gid, _ = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("插话成功"), sse("被停轮结论")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"}).json()["task_id"]
    wait_for(lambda: (work / "started").exists())
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 现在插话"}).json()["task_id"]
    mid = timeline(client, gid)[1]["id"]
    item = next(r for r in queue_items(client, gid) if r["id"] == mid)
    assert item["status"] == "queued" and item["mentions"] == ["a1"]
    assert item["task_ids"] == [second]

    assert client.post(f"/api/sessions/{gid}/team-messages/{mid}/interject").json()["receipt"] == second
    assert wait_task(client, first)["status"] == "cancelled"
    cut_in = wait_task(client, second)
    assert cut_in["status"] == "succeeded" and cut_in["result"] == "插话成功"
    assert any(r["kind"] == "notice" and r["task_id"] == first for r in timeline(client, gid))
    assert client.post(f"/api/sessions/{gid}/team-messages/{mid}/interject").status_code == 409


def test_team_interject_refused_while_a_member_is_compacting(client, work):
    """压缩进行中不能插话（ADR 0036，票 06）：服务端拒绝，排队轮保持不动。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("排队轮")]
    client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"})
    wait_for(lambda: (work / "started").exists())
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 想插话"}).json()["task_id"]
    mid = timeline(client, gid)[1]["id"]
    # 成员会话里放一条正在压缩的轮（这里只验插话的准入判断）
    db = client.state.db
    db.insert_task("rcpt_compact_", "压缩", str(work), "panel",
                   members["a1"]["session_id"], "compact")
    db.update_task("rcpt_compact_", status="running")
    try:
        r = client.post(f"/api/sessions/{gid}/team-messages/{mid}/interject")
        assert r.status_code == 409 and "compaction" in r.json()["detail"]
        assert db.get_task(second)["status"] == "queued"
    finally:
        db.execute("DELETE FROM tasks WHERE id = ?", ("rcpt_compact_",))
        client.post(f"/api/sessions/{gid}/team-stop")


def test_migration_adds_withdrawn_to_an_old_team_timeline(tmp_path):
    import sqlite3

    from mrouteagent.db import Database

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE team_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'user', speaker TEXT NOT NULL DEFAULT '',
          task_id TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
    """)
    con.close()
    db = Database(path)
    cols = [r["name"] for r in db.all("PRAGMA table_info(team_messages)")]
    assert "withdrawn" in cols
    assert db.one("SELECT withdrawn FROM team_messages") is None
    db.close()


def test_migration_clears_withdrawn_rows_their_derived_rows_and_broadcasts(tmp_path):
    """旧库里标了 withdrawn=1 的行及其派生 reply 行在启动时清掉，未撤回消息、
    其它会话与广播里的其它段落保留；重复启动幂等（ADR 0129）。"""
    from mrouteagent.db import Database

    path = tmp_path / "old.db"
    db = Database(path)
    gid = "g_old"
    member = "s_member"
    db.insert_session(gid, str(tmp_path), "team", title="👥 agent团队")
    db.insert_session(member, str(tmp_path), "chat")
    db.update_session(member, team_id=gid)
    keep_mid = db.add_team_message(gid, "user", "", "", "保留的一条")
    drop_mid = db.add_team_message(gid, "user", "", "", "旧的已撤回")
    draft_mid = db.add_team_message(gid, "user", "", "", "没派过轮的旧撤回")
    db.insert_task("t_drop", "旧的已撤回", str(tmp_path), "panel", session_id=member,
                   mode="chat", meta={"team_message_id": drop_mid})
    db.insert_task("t_keep", "保留的一条", str(tmp_path), "panel", session_id=member,
                   mode="chat", meta={"team_message_id": keep_mid})
    drop_reply = db.add_team_message(gid, "reply", "a1", "t_drop", "旧的回复")
    keep_reply = db.add_team_message(gid, "reply", "a1", "t_keep", "留着的回复")
    # 模拟旧行为：先按当时未撤回写了广播，再撤回保留行并标 withdrawn=1
    db.append_team_broadcast(member, db.team_broadcast(gid, 0))
    db.execute("UPDATE team_messages SET withdrawn = 1 WHERE id IN (?, ?)", (drop_mid, draft_mid))
    db.close()

    db = Database(path)
    try:
        assert db.team_message(gid, drop_mid) is None
        assert db.team_message(gid, draft_mid) is None
        assert db.team_message(gid, drop_reply) is None
        assert db.team_message(gid, keep_mid) is not None
        assert db.team_message(gid, keep_reply) is not None
        content = "".join(m["content"] for m in json.loads(db.get_session(member)["messages"])
                          if m.get("_team_broadcast"))
        assert "旧的已撤回" not in content and "旧的回复" not in content
        assert "没派过轮的旧撤回" not in content
        assert "保留的一条" in content and "留着的回复" in content
    finally:
        db.close()
    # 重复启动幂等
    db = Database(path)
    try:
        assert db.team_message(gid, keep_mid) is not None
        assert db.team_message(gid, keep_reply) is not None
    finally:
        db.close()


# -- 票 09：群聊摘要压缩 ----------------------------------------------------

def _summary_requests(fake):
    """模型请求里由群聊摘要那句 system 文案标识的一次性无工具调用。"""
    return [r for r in fake.requests if any(
        m.get("role") == "system" and "summarize an agent team" in str(m.get("content"))
        for m in r["messages"])]


def test_team_summary_triggers_once_above_the_threshold(client, work):
    db = client.state.db
    db.set_setting("team_summary_threshold_chars", 20)
    gid, members = team(client, work)
    old = "旧消息内容很长很长很长很长很长很长很长很长很长"
    client.fake.scripts["m"] = [sse("旧的答复"), sse("关键决定：A；未完成：B；成员结论：C")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": old}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    wait_for(lambda: db.get_team_summary(gid) is not None)
    summary = db.get_team_summary(gid)
    items = timeline(client, gid)
    assert summary["count"] == 2  # user + reply
    assert summary["through_id"] == items[-1]["id"]
    assert "关键决定" in summary["text"]
    reqs = _summary_requests(client.fake)
    assert len(reqs) == 1  # 同一段历史只压一次
    prompt = reqs[0]["messages"][-1]["content"]
    assert f"[用户] {old}" in prompt
    assert "[成员 通用 agent] 旧的答复" in prompt
    # 群视图拿到边界信息，但不拿摘要正文；时间线仍旧保留原行
    view = client.get(f"/api/sessions/{gid}/team-messages").json()
    assert view["summary"]["through_id"] == summary["through_id"]
    assert view["summary"]["count"] == 2
    assert "关键决定" not in json.dumps(view["summary"], ensure_ascii=False)
    assert [i["kind"] for i in view["items"]] == ["user", "reply"]
    # 摘要只活在群上：不写会话历史，也不改时间线原文；成员会话自己的压缩不受影响
    assert "关键决定" not in db.get_session(members[""]["session_id"])["messages"]
    assert all("关键决定" not in i["text"] for i in timeline(client, gid))
    # 阈值内的后续消息不重复触发
    client.fake.scripts["m"] = [sse("短答")]
    sent2 = client.post(f"/api/sessions/{gid}/messages", json={"text": "短"}).json()
    assert wait_task(client, sent2["task_id"])["status"] == "succeeded"
    assert db.get_team_summary(gid)["through_id"] == summary["through_id"]
    assert len(_summary_requests(client.fake)) == 1


def test_team_summary_does_not_run_below_the_default_threshold(client, work):
    gid, _ = team(client, work)
    client.fake.scripts["m"] = [sse("短答")]
    for text in ("第一条", "第二条", "第三条"):
        sent = client.post(f"/api/sessions/{gid}/messages", json={"text": text}).json()
        assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    assert client.state.db.get_setting("team_summary_threshold_chars") == 20000
    assert client.state.db.get_team_summary(gid) is None
    assert _summary_requests(client.fake) == []
    assert client.get(f"/api/sessions/{gid}/team-messages").json()["summary"] is None


def test_team_summary_replaces_old_context_and_new_members_skip_the_originals(client, work):
    db = client.state.db
    db.set_setting("team_summary_threshold_chars", 20)
    gid, members = team(client, work)
    old = "旧消息内容很长很长很长很长很长很长很长很长很长"
    client.fake.scripts["m"] = [sse("旧答复"), sse("摘要说：决定 X，未完成 Y，a1 结论 Z")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": old}).json()
    wait_task(client, sent["task_id"])
    wait_for(lambda: db.get_team_summary(gid) is not None)
    summary = db.get_team_summary(gid)
    # 直接取广播文本：已摘要区间换成摘要，原文一行都不再进广播。
    context, seen = db.team_context(gid, 0)
    assert "摘要说" in context
    assert old not in context and "旧答复" not in context
    assert seen == summary["through_id"]
    # 真实派发给一位新成员（无旧历史、游标在摘要边界）：广播是摘要 + 新消息。
    db.update_session(members["a1"]["session_id"], team_seen=0, messages="[]")
    client.fake.scripts["m"] = [sse("A1 的新答复")]
    sent2 = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 新问题"}).json()
    assert wait_task(client, sent2["task_id"])["session_id"] == members["a1"]["session_id"]
    reqs = model_requests(client.fake, "【群聊上下文·广播】")
    assert reqs
    texts = [m["content"] for m in reqs[-1]["messages"] if m.get("role") == "user"]
    assert any("摘要说" in t for t in texts) and texts[-1] == "@a1 新问题"
    assert not any(old in t or "旧答复" in t for t in texts)
    assert db.get_session(members["a1"]["session_id"])["team_seen"] >= summary["through_id"]
    # 摘要之后新建的成员：按建群时同样的游标初始化，不重放旧原文或摘要。
    new_sid = client.state.tasks.create_session(str(work))
    db.update_session(new_sid, agent="a1", team_id=gid, team_seen=summary["through_id"])
    own = db.team_broadcast(gid, summary["through_id"])["text"]
    assert old not in own and "摘要说" not in own
    mid = db.add_team_message(gid, "user", "", "", "新成员的第一条")
    db.append_team_broadcast(new_sid, db.team_broadcast(gid, summary["through_id"]))
    saved = json.loads(db.get_session(new_sid)["messages"])
    assert any("新成员的第一条" in m["content"] for m in saved if m.get("_team_broadcast"))
    assert not any(old in m["content"] or "摘要说" in m["content"]
                   for m in saved if m.get("_team_broadcast"))


def test_team_summary_is_visible_in_the_group_stream(team_server):
    api, state, gid, fake = team_server
    state.db.set_setting("team_summary_threshold_chars", 20)
    fake.scripts["m"] = [sse("答复"), sse("摘要正文")]
    api.post(f"/api/sessions/{gid}/messages", json={"text": "很长" * 12})
    wait_for(lambda: state.db.get_team_summary(gid) is not None)
    with api.stream("GET", f"/api/sessions/{gid}/team-stream") as r:
        got = _read_sse(r, until=lambda g: any(e["type"] == "caught_up" for e in g))
    snap = next(e for e in got if e["type"] == "team_state")
    info = state.db.team_summary_info(gid)
    assert snap["data"]["summary"] == info
    assert info["count"] == 2


def test_team_summary_rolls_forward_on_a_fresh_threshold_worth_of_messages(client, work):
    db = client.state.db
    db.set_setting("team_summary_threshold_chars", 20)
    gid, _ = team(client, work)
    client.fake.scripts["m"] = [sse("答一"), sse("摘要一：决定 1"), sse("答二"), sse("摘要二：决定 2")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "很" * 30}).json()
    wait_task(client, first["task_id"])
    wait_for(lambda: db.get_team_summary(gid) is not None)
    one = db.get_team_summary(gid)
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "长" * 30}).json()
    wait_task(client, second["task_id"])
    wait_for(lambda: (db.get_team_summary(gid) or {}).get("through_id", 0) > one["through_id"])
    two = db.get_team_summary(gid)
    assert "摘要二" in two["text"] and two["through_id"] > one["through_id"]
    reqs = _summary_requests(client.fake)
    assert len(reqs) == 2
    assert "<previous_summary>" in reqs[-1]["messages"][-1]["content"]
    assert "摘要一" in reqs[-1]["messages"][-1]["content"]


# -- 票 10 / ADR 0122：广播落史与子任务回流 ---------------------------------

def test_group_context_lands_in_member_history_only_once(client, work):
    """成员会话历史里有一条群广播，含此前用户消息与回复；说话人不广播给自己。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("通用答复"), sse("A1答复"), sse("A1再答")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "第一条要记住的"}).json()
    assert wait_task(client, first["task_id"])["status"] == "succeeded"
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 第二条"}).json()
    assert wait_task(client, second["task_id"])["status"] == "succeeded"

    def broadcasts(sid):
        return [m for m in json.loads(client.state.db.get_session(sid)["messages"])
                if m.get("_team_broadcast")]

    # 用户消息一落群就进空闲成员的历史，不等被点名成员回复
    b2 = broadcasts(members["b2"]["session_id"])
    assert any("第一条要记住的" in m["content"] for m in b2)
    a1 = broadcasts(members["a1"]["session_id"])
    text = "\n".join(m["content"] for m in a1)
    assert len(a1) == 2  # 用户消息落群一次、通用成员回复落库一次
    assert "第一条要记住的" in text and "通用答复" in text
    assert all(m["role"] == "user" and m["_team_broadcast"] for m in a1)
    # 同一条历史不会被后续轮次重复广播
    third = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 第三条"}).json()
    assert wait_task(client, third["task_id"])["status"] == "succeeded"
    assert len(broadcasts(members["a1"]["session_id"])) == 2
    # 通用成员自己的回复作为 assistant 在自己的历史里，不另广播一份给自己
    general = broadcasts(members[""]["session_id"])
    assert not any("通用答复" in m["content"] for m in general), [m["content"] for m in general]


def test_delegated_subtask_start_and_result_flow_back_to_the_group(client, work):
    """子任务开始时群里先有带回执的提示，终态时结论节选回流并广播给空闲成员。"""
    gid, members = team(client, work)
    db = client.state.db
    # 回流行的说话人按 agent YAML 的 name 显示：自带 developer 文件，不指望本机
    # 系统 agent 目录里恰好有同名 agent（各机器不一样，曾按机器名开发工程师写死）
    (work / ".agents" / "agents" / "developer.yaml").write_text(
        "description: 开发\nname: 开发工程师\n", encoding="utf-8")
    parent = "rcpt_parent_for_child"
    child = "rcpt_child_in_team"
    db.insert_task(parent, "父轮", str(work), "panel", members["a1"]["session_id"], "chat")
    db.update_task(parent, status="running")
    db.insert_task(child, "子任务", str(work), "panel", None, "task",
                   meta={"team_group_id": gid}, agent="developer")
    db.update_task(child, status="running")

    client.state.tasks.emit(parent, "subtask_spawned", {
        "child": child, "index": 0, "description": "检查代码", "session_id": db.get_task(child)["session_id"]})
    wait_for(lambda: any(r["task_id"] == child for r in timeline(client, gid)))
    started = next(r for r in timeline(client, gid) if r["task_id"] == child)
    assert started["kind"] == "notice" and "检查代码" in started["text"] and child in started["text"]

    db.update_task(child, status="succeeded", result="子任务结论：地面已无限延伸")
    client.state.tasks.emit(child, "status", {"status": "succeeded"})
    wait_for(lambda: len([r for r in timeline(client, gid) if r["task_id"] == child]) == 2)
    done = [r for r in timeline(client, gid) if r["task_id"] == child][-1]
    assert done["kind"] == "reply" and done["speaker"] == "子任务 开发工程师"
    assert "地面已无限延伸" in done["text"]
    wait_for(lambda: any("地面已无限延伸" in m["content"]
                         for m in json.loads(db.get_session(members[""]["session_id"])["messages"])
                         if m.get("_team_broadcast")))


def test_withdraw_removes_the_broadcast_from_member_histories(client, work):
    """撤回群消息：成员历史里对应的广播段落与被删派生行的段落一起移除，未撤回的段仍留着。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("要被删的回复"), sse("留下的回复")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "会被撤回的一条"}).json()
    assert wait_task(client, first["task_id"])["status"] == "succeeded"
    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 留下的一条"}).json()
    assert wait_task(client, second["task_id"])["status"] == "succeeded"
    sid = members["a1"]["session_id"]
    gen = members[""]["session_id"]
    before = [m for m in json.loads(client.state.db.get_session(sid)["messages"])
              if m.get("_team_broadcast")]
    assert before and any("会被撤回的一条" in m["content"] for m in before)
    items = timeline(client, gid)
    user_mid, reply_mid = items[0]["id"], items[1]["id"]
    result = client.post(f"/api/sessions/{gid}/team-messages/{user_mid}/withdraw").json()
    assert result["deleted_ids"] == [user_mid, reply_mid]
    after = [m for m in json.loads(client.state.db.get_session(sid)["messages"])
             if m.get("_team_broadcast")]
    assert not any("会被撤回的一条" in m["content"] for m in after)
    assert not any("要被删的回复" in m["content"] for m in after)
    # 同一条广播里的其它行不跟着一起消失（ADR 0122：按行删段落）
    gen_after = [m for m in json.loads(client.state.db.get_session(gen)["messages"])
                 if m.get("_team_broadcast")]
    assert any("留下的一条" in m["content"] for m in gen_after)
    assert any("留下的回复" in m["content"] for m in gen_after)


# -- ADR 0123：回数、成员详情返回与上下文、已取消标识 -------------------------

def test_team_turns_count_user_messages_and_member_detail_points_to_team(client, work):
    """群对话的 turns = 未撤回的用户消息数；成员会话的 /sessions/{id} 带所属群。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("回答一"), sse("回答二")]
    first = client.post(f"/api/sessions/{gid}/messages", json={"text": "第一条"}).json()
    wait_task(client, first["task_id"])
    assert client.get("/api/sessions").json()["items"][0]["turns"] == 1
    assert client.get(f"/api/sessions/{gid}/info").json()["turns"] == 1

    second = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 第二条"}).json()
    wait_task(client, second["task_id"])
    listing = client.get("/api/sessions?source=team").json()["items"]
    assert listing[0]["turns"] == 2  # 一次用户发言算一回，不按成员轮数叠
    assert client.get(f"/api/sessions/{gid}/info").json()["turns"] == 2

    # 撤回的消息不算沟通回数
    mid = next(r["id"] for r in timeline(client, gid) if r["kind"] == "user")
    assert client.post(f"/api/sessions/{gid}/team-messages/{mid}/withdraw").json()["ok"]
    assert client.get("/api/sessions").json()["items"][0]["turns"] == 1

    # 成员详情附带所属群，群容器自身与普通会话为 None
    group = client.get(f"/api/sessions/{gid}").json()
    assert group["team"] is None
    a1 = client.get(f"/api/sessions/{members['a1']['session_id']}").json()
    assert a1["team"] == {"id": gid, "title": group["title"]}
    plain = client.post("/api/sessions", json={"cwd": str(work)}).json()
    assert plain["team"] is None


def test_each_new_team_context_has_independent_member_sub_sessions(client, work):
    """每个新的群上下文各建自己的成员子会话：不共会话、team 指回各自的群。"""
    gid1, members1 = team(client, work)
    gid2, members2 = team(client, work)
    assert gid1 != gid2
    for agent in ("", "a1"):
        assert members1[agent]["session_id"] != members2[agent]["session_id"]
        s1 = client.get(f"/api/sessions/{members1[agent]['session_id']}").json()
        s2 = client.get(f"/api/sessions/{members2[agent]['session_id']}").json()
        assert s1["team"]["id"] == gid1 and s2["team"]["id"] == gid2


def test_cancelled_member_turn_carries_status_for_the_badge(client, work):
    """被取消的成员轮在群时间线行上带任务状态 cancelled（ADR 0123）。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse(tool_calls=[SLOW_TOOL]), sse("收尾")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 慢慢做"}).json()["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{sent}").json()["status"] == "running")
    wait_for(lambda: (work / "started").exists())
    assert client.post(f"/api/sessions/{gid}/team-stop").json()["cancelled"] >= 1
    wait_for(lambda: any(r["kind"] == "notice" and r["task_id"] == sent
                         for r in timeline(client, gid)))
    notice = next(r for r in timeline(client, gid) if r["task_id"] == sent and r["kind"] == "notice")
    assert notice["speaker"] == "a1" and notice["text"]
    assert notice["task"]["status"] == "cancelled"


# -- ADR 0124：成员模式（禁子智能体）与成员回复 @ 路由 -------------------------

def test_member_mode_has_no_subagent_tools_and_prompts_team_mentions(client, work):
    """成员会话是 team_member 模式：即使 agent 开了 subagents 也拿不到子智能体工具；
    提示词的 <mode> 段就是团队协作段（不再是 chat 段，也没有 <agent_team>）；
    普通会话仍保留子智能体工具。"""
    (work / ".agents" / "agents" / "a1.yaml").write_text(
        "description: 测试 agent\nsubagents: true\n", encoding="utf-8")
    gid, members = team(client, work)
    plain = client.post("/api/sessions", json={"cwd": str(work), "agent": "a1"}).json()
    plain_info = client.get(f"/api/sessions/{plain['id']}/info").json()
    assert "mcp__mrouteagent__submit_tasks" in plain_info["tools"]
    assert client.get(f"/api/sessions/{plain['id']}").json()["mode"] == "chat"
    assert client.get(f"/api/sessions/{gid}").json()["mode"] == "team"
    for key in ("", "a1"):
        mid = members[key]["session_id"]
        view = client.get(f"/api/sessions/{mid}").json()
        assert view["mode"] == "team_member"
        info = client.get(f"/api/sessions/{mid}/info").json()
        assert not any(t.startswith("mcp__mrouteagent__") for t in info["tools"]), info["tools"]
        prompt = info["system_prompt"]
        assert "<mode>" in prompt and "Mode: team member" in prompt and "</mode>" in prompt
        assert "Your teammates:" in prompt and "@b2" in prompt and "@main" in prompt
        assert "A person is talking with you in a chat panel" not in prompt
        assert "<agent_team>" not in prompt
        assert "<parallel_tasks>" not in prompt

    # 实际一轮发给模型的工具与提示词同样收口
    client.fake.scripts["m"] = [sse("好的")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 你好"}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    req = client.fake.requests[-1]
    names = [t["function"]["name"] for t in req.get("tools", [])]
    assert "mcp__mrouteagent__submit_tasks" not in names
    system = req["messages"][0]["content"]
    assert "Mode: team member" in system and "Your teammates:" in system
    assert "<agent_team>" not in system
    assert "<parallel_tasks>" not in system


def test_team_members_use_the_yaml_display_name_for_lists_and_mentions(client, work):
    """agent YAML 的 name 是显示名：成员清单带 display_name，@显示名 能路由到该成员；
    成员提示词按 agent 名（YAML 文件名）点名，显示名只放括号里给人看（2026-12-27），
    内部 speaker 与任务仍记 agent 名。"""
    (work / ".agents" / "agents" / "a1.yaml").write_text(
        "name: 数据分析师\ndescription: 测试 agent\n", encoding="utf-8")
    client.fake.scripts["m"] = [sse("收到")]
    gid, members = team(client, work)
    assert members["a1"]["name"] == "a1" and members["a1"]["display_name"] == "数据分析师"
    # 成员提示词按 agent 名点名、显示名只在括号里（带空格的显示名不列）；@显示名 仍能路由
    info = client.get(f"/api/sessions/{members['a1']['session_id']}/info").json()
    assert "@a1(数据分析师)" in info["system_prompt"] and "@b2" in info["system_prompt"]
    assert "@数据分析师" not in info["system_prompt"]
    assert "by their @id" in info["system_prompt"]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@数据分析师 请开始"}).json()
    task = wait_task(client, sent["task_id"])
    assert task["session_id"] == members["a1"]["session_id"] and task["status"] == "succeeded"
    # 群时间线的 speaker 存 agent 名，显示名由成员表映射
    row = next(i for i in timeline(client, gid) if i["kind"] == "user")
    assert "@数据分析师" in row["text"]


def test_agent_reply_mention_routes_to_another_member(client, work):
    """成员最终回复里的 @ 成员触发 @ 路由：不新增 user 行，回复原文是下一位指令。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("做完了，@b2 请复核"), sse("复核通过")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 做一件事"}).json()
    first = wait_task(client, sent["task_id"])
    assert first["session_id"] == members["a1"]["session_id"]
    wait_for(lambda: len(timeline(client, gid)) >= 3)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2")]
    second_id = items[2]["task_id"]
    second = wait_task(client, second_id)
    assert second["session_id"] == members["b2"]["session_id"] and second["result"] == "复核通过"
    task2 = client.state.db.get_task(second_id)
    assert task2["instruction"] == "做完了，@b2 请复核"  # 回复原文作为指令，@ 保留
    meta = json.loads(task2["meta"] or "{}")
    assert meta["team_hop"] == 1 and meta["team_message_id"] == items[1]["id"]
    # b2 拿到的是本轮指令，不是先广播一份、再指令一份
    reqs = model_requests(client.fake, "做完了，@b2 请复核")
    assert len(reqs) == 1
    texts = [m["content"] for m in reqs[-1]["messages"] if m.get("role") == "user"]
    assert texts[-1] == "做完了，@b2 请复核"
    assert sum("做完了，@b2 请复核" in t for t in texts) == 1
    saved = json.loads(client.state.db.get_session(members["b2"]["session_id"])["messages"])
    broadcasts = [m["content"] for m in saved if m.get("_team_broadcast")]
    assert not any("做完了，@b2 请复核" in c for c in broadcasts)
    assert client.state.db.team_jobs_for_group(gid) == []


def test_agent_reply_multiple_mentions_relay_in_order(client, work):
    """回复里点名多个成员：按出现顺序接力，同一回复的各跳共用同一 team_hop。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("@b2 复核 @main 汇总"), sse("复核完成"), sse("已汇总")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 发起"}).json()
    first = wait_task(client, sent["task_id"])
    assert first["session_id"] == members["a1"]["session_id"]
    wait_for(lambda: len(timeline(client, gid)) >= 4)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2"), ("reply", "")]
    second = wait_task(client, items[2]["task_id"])
    third = wait_task(client, items[3]["task_id"])
    assert second["session_id"] == members["b2"]["session_id"] and second["result"] == "复核完成"
    assert third["session_id"] == members[""]["session_id"] and third["result"] == "已汇总"
    for row in items[2:]:
        task = client.state.db.get_task(row["task_id"])
        assert task["instruction"] == "@b2 复核 @main 汇总"
        meta = json.loads(task["meta"] or "{}")
        assert meta["team_hop"] == 1 and meta["team_message_id"] == items[1]["id"]
    assert client.state.db.team_jobs_for_group(gid) == []


def test_agent_reply_self_or_invalid_mentions_do_not_route(client, work):
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("@a1 自己 @nobody 打错 @all")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 只回一句"}).json()
    first = wait_task(client, sent["task_id"])
    assert first["status"] == "succeeded"
    wait_for(lambda: len(timeline(client, gid)) == 2)
    assert not client.state.db.team_unfinished_tasks(gid)
    assert client.state.db.team_jobs_for_group(gid) == []
    assert len(client.state.db.all(
        "SELECT id FROM tasks WHERE session_id IN (SELECT id FROM sessions WHERE team_id = ?)", (gid,))) == 1


def test_agent_mentions_stop_after_max_hops_loop_guard(client, work):
    """A/B 互 @：识别到循环后停止自动接力，显示提示并交给通用 agent 给出结论。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [
        sse("@b2 ping1"), sse("@a1 ping2"), sse("@b2 ping3"), sse("@a1 ping4"),
        sse("互聊已停止，结论如下")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 开始互聊"}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    wait_for(lambda: len(timeline(client, gid)) == 7, timeout=15)
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid), timeout=15)
    time.sleep(0.2)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2"), ("reply", "a1"),
        ("reply", "b2"), ("notice", "b2"), ("reply", "")]
    assert "接力已停止" in items[5]["text"] and "互 @ 循环" in items[5]["text"]
    assert items[6]["text"] == "互聊已停止，结论如下"
    hops = [json.loads(client.state.db.get_task(i["task_id"])["meta"] or "{}").get("team_hop", 0)
            for i in items[1:5]]
    assert hops == [0, 1, 2, 3]
    wrap = client.state.db.get_task(items[6]["task_id"])
    assert json.loads(wrap["meta"] or "{}").get("team_wrap_up") is True
    assert client.state.db.team_jobs_for_group(gid) == []


def test_agent_mentions_hop_full_shows_notice_and_general_conclusion(client, work, monkeypatch):
    """接力到 hop 上限：显示停止提示，并由通用 agent 给出收尾结论（收尾轮不再接力）。"""
    from mrouteagent import tasks as tasks_mod
    monkeypatch.setattr(tasks_mod, "TEAM_MENTION_MAX_HOPS", 1)
    gid, members = team(client, work)
    client.fake.scripts["m"] = [
        sse("请 @b2 复核"), sse("请 @a1 确认"), sse("通用结论：已完成复核，待确认一项")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 开始"}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    wait_for(lambda: len(timeline(client, gid)) == 5, timeout=15)
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid), timeout=15)
    time.sleep(0.2)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2"), ("notice", "b2"), ("reply", "")]
    notice = items[3]
    assert "已达接力上限（1 跳）" in notice["text"] and "@a1" in notice["text"]
    assert "通用Agent" in notice["text"]
    general_task = client.state.db.get_task(items[4]["task_id"])
    assert general_task["session_id"] == members[""]["session_id"]
    assert general_task["result"] == "通用结论：已完成复核，待确认一项"
    meta = json.loads(general_task["meta"] or "{}")
    assert meta.get("team_wrap_up") is True
    assert "接力已停止" in general_task["instruction"] and "@a1" in general_task["instruction"]
    # a1 没有被再次派发：一轮 a1、一轮 b2、一轮通用 agent 收尾
    assert len(client.fake.requests) == 3


def test_agent_reply_mentions_relay_past_three_hops_without_loop(client, work):
    """成员回复 @ 的自动接力不再按固定 3 跳截断（ADR 0124 2026-12-27 修订）：
    a1→b2→a1→c3→a1 这种正常回访要能继续接力。"""
    (work / ".agents" / "agents" / "c3.yaml").write_text(
        "description: 第三个测试 agent\n", encoding="utf-8")
    gid, members = team(client, work)
    client.fake.scripts["m"] = [
        sse("请 @b2 复核"),
        sse("请 @a1 确认"),
        sse("请 @c3 汇总"),
        sse("请 @a1 验收"),
        sse("验收完成"),
    ]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 开始"}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    wait_for(lambda: len(timeline(client, gid)) == 6, timeout=20)
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid), timeout=20)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2"), ("reply", "a1"),
        ("reply", "c3"), ("reply", "a1")]
    hops = [json.loads(client.state.db.get_task(i["task_id"])["meta"] or "{}").get("team_hop", 0)
            for i in items[1:]]
    assert hops == [0, 1, 2, 3, 4]
    last = wait_task(client, items[-1]["task_id"])
    assert last["result"] == "验收完成"


def test_direct_member_chat_reply_mention_routes_into_team(client, work):
    """从 agent 详情直接对话（成员会话）的回复里 @ 另一成员，同样进入群 @ 路由。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("请 @b2 接手复核"), sse("复核完成")]
    sent = client.post(f"/api/sessions/{members['a1']['session_id']}/messages",
                       json={"text": "把复核交给 b2"}).json()
    first = wait_task(client, sent["task_id"])
    assert first["session_id"] == members["a1"]["session_id"]
    wait_for(lambda: len(timeline(client, gid)) >= 2)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [("reply", "a1"), ("reply", "b2")]
    second = wait_task(client, items[1]["task_id"])
    assert second["session_id"] == members["b2"]["session_id"] and second["result"] == "复核完成"
    meta = json.loads(client.state.db.get_task(second["id"])["meta"] or "{}")
    assert meta["team_hop"] == 1 and meta["team_message_id"] == items[0]["id"]


def test_parse_mentions_accepts_annotated_member_ids(client, work):
    """成员 id 后可跟结构标注（如 @developer（P0）：…），按分隔符取最长前缀
    匹配 agent 名或 YAML 显示名；@a1! 等非法写法仍不误匹配。"""
    from mrouteagent.tasks import parse_mentions

    members = [{"agent": ""}, {"agent": "a1", "display_name": "开发"}, {"agent": "b2"}]
    assert parse_mentions("@developer（P0）：… @tester（P0，并行）",
                          [{"agent": ""}, {"agent": "developer"}, {"agent": "tester"}]) == ["developer", "tester"]
    assert parse_mentions("@a1（P0） @b2: 复核 @开发（P1） 看看", members) == ["a1", "b2"]
    assert parse_mentions("@开发(P1) 看看", members) == ["a1"]
    assert parse_mentions("@main（收尾）", members) == [""]
    assert parse_mentions("@a1! @nobody x@a1", members) == []


def test_agent_reply_annotated_mentions_relay_in_order(client, work):
    """带任务标注的 @ 成员回复沿用现有接力链路，按出现顺序逐个接力。"""
    gid, members = team(client, work)
    client.fake.scripts["m"] = [sse("@b2（P0） @main（收尾）"), sse("b2 完成"), sse("已汇总")]
    sent = client.post(f"/api/sessions/{gid}/messages", json={"text": "@a1 发起"}).json()
    assert wait_task(client, sent["task_id"])["status"] == "succeeded"
    wait_for(lambda: len(timeline(client, gid)) >= 4, timeout=15)
    wait_for(lambda: not client.state.db.team_unfinished_tasks(gid), timeout=15)
    items = timeline(client, gid)
    assert [(i["kind"], i["speaker"]) for i in items] == [
        ("user", ""), ("reply", "a1"), ("reply", "b2"), ("reply", "")]
    assert wait_task(client, items[2]["task_id"])["result"] == "b2 完成"
    assert wait_task(client, items[3]["task_id"])["result"] == "已汇总"
    for row in items[2:]:
        assert client.state.db.get_task(row["task_id"])["instruction"] == "@b2（P0） @main（收尾）"
