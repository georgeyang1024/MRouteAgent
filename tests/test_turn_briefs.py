# 文件说明：接入会话查看器按页取轮次概要的接口 GET /api/sessions/{id}/turns 的测试（ADR 0069）
# 时间：2026-11-22
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from mrouteagent.app import State, create_app


@pytest.fixture
def client(tmp_path):
    """一个不跑模型的服务：轮次和事件直接写进库里，只测读取。"""
    state = State(tmp_path / "data.db")
    panel = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=panel) as c:
        c.state = state
        yield c


def make_session(db, tmp_path, turns: int, sid: str = "s_long") -> list[str]:
    """建一个有 `turns` 轮、每轮都已成功的对话会话，返回各轮 id（从旧到新）。"""
    db.insert_session(sid, str(tmp_path), "chat", title="钉钉群")
    ids = []
    with db.transaction():  # one commit for them all: a commit each made this take seconds
        for i in range(turns):
            tid = f"rcpt_{sid}_{i:04d}"
            db.insert_task(tid, f"消息 {i}", str(tmp_path), "integration", session_id=sid, mode="chat")
            db.add_event(tid, "llm_call", {"content": f"回复 {i}", "tool_calls": [], "model": "m"})
            db.update_task(tid, status="succeeded", result=f"回复 {i}", started_at=1.0, finished_at=2.0,
                           models='["m"]', rounds=1)
            ids.append(tid)
    return ids


def test_without_a_cursor_the_latest_page_comes_oldest_first(client, tmp_path):
    ids = make_session(client.state.db, tmp_path, 120)
    out = client.get("/api/sessions/s_long/turns").json()
    assert [t["id"] for t in out["items"]] == ids[70:]
    assert out["remaining"] == 70
    assert out["session"]["id"] == "s_long" and out["session"]["cwd"] == str(tmp_path)
    assert out["session"]["title"] == "钉钉群"


def test_before_pages_back_until_nothing_remains(client, tmp_path):
    ids = make_session(client.state.db, tmp_path, 120)
    page = client.get(f"/api/sessions/s_long/turns?before={ids[70]}").json()
    assert [t["id"] for t in page["items"]] == ids[20:70]
    assert page["remaining"] == 20
    last = client.get(f"/api/sessions/s_long/turns?before={ids[20]}").json()
    assert [t["id"] for t in last["items"]] == ids[:20]
    assert last["remaining"] == 0


def test_limit_has_a_ceiling(client, tmp_path):
    make_session(client.state.db, tmp_path, 230)
    out = client.get("/api/sessions/s_long/turns?limit=1000").json()
    assert len(out["items"]) == 200 and out["remaining"] == 30
    assert len(client.get("/api/sessions/s_long/turns?limit=5").json()["items"]) == 5


def test_from_returns_that_turn_and_every_later_one_unpaged(client, tmp_path):
    ids = make_session(client.state.db, tmp_path, 120)
    out = client.get(f"/api/sessions/s_long/turns?from={ids[10]}").json()
    assert [t["id"] for t in out["items"]] == ids[10:]
    assert out["remaining"] is None


def test_a_turn_of_another_session_or_a_deleted_session_is_not_found(client, tmp_path):
    db = client.state.db
    make_session(db, tmp_path, 3)
    other = make_session(db, tmp_path, 1, sid="s_other")
    assert client.get(f"/api/sessions/s_long/turns?before={other[0]}").status_code == 404
    assert client.get(f"/api/sessions/s_long/turns?from={other[0]}").status_code == 404
    assert client.get("/api/sessions/s_missing/turns").status_code == 404
    db.soft_delete_session("s_long")
    assert client.get("/api/sessions/s_long/turns").status_code == 404


def test_a_failed_turn_with_a_report_carries_it(client, tmp_path):
    db = client.state.db
    ok, failed, cancelled, queued = make_session(db, tmp_path, 4)
    db.update_task(failed, status="failed", result="半截话", error="所有模型都失败了")
    db.update_task(cancelled, status="cancelled", result=None)
    db.update_task(queued, status="queued", result=None, finished_at=None)
    items = {t["id"]: t for t in client.get("/api/sessions/s_long/turns").json()["items"]}
    assert items[ok]["result"] == "回复 0" and items[ok]["status"] == "succeeded"
    assert items[failed]["result"] == "半截话" and items[failed]["error"] == "所有模型都失败了"
    assert items[failed]["status"] == "failed"  # a report has no status of its own (ADR 0103)
    assert items[cancelled]["result"] is None and items[cancelled]["status"] == "cancelled"
    assert items[queued]["status"] == "queued"
    brief = items[ok]
    for key in ("mode", "instruction", "attachments", "created_at", "started_at", "finished_at",
                "models", "rounds", "tool_calls", "switches", "compactions", "context_tokens", "context_window"):
        assert key in brief, key
    assert brief["models"] == ["m"] and brief["attachments"] == [] and brief["instruction"] == "消息 0"


def test_failovers_and_compactions_inside_a_turn_are_counted(client, tmp_path):
    db = client.state.db
    turn, compact = make_session(db, tmp_path, 2)
    db.add_event(turn, "failover", {"from": "m", "to": "n"})
    db.add_event(turn, "failover", {"from": "n", "to": "k"})
    db.add_event(turn, "compaction", {"model": "k", "before_tokens": 9000, "after_tokens": 800, "summary": "…"})
    db.update_task(turn, models='["m", "n", "k"]')
    # 压缩轮：它自己的那次压缩不算「这一轮里自动压缩过」，而是带出压缩前后的 token 数
    db.execute("UPDATE tasks SET mode = 'compact' WHERE id = ?", (compact,))
    db.add_event(compact, "compaction", {"model": "m", "before_tokens": 42000, "after_tokens": 3000,
                                         "summary": "…", "manual": True})
    items = {t["id"]: t for t in client.get("/api/sessions/s_long/turns").json()["items"]}
    assert items[turn]["switches"] == 2 and items[turn]["compactions"] == 1
    assert items[turn]["models"] == ["m", "n", "k"]
    assert items[turn].get("compaction") is None
    assert items[compact]["compactions"] == 0
    assert items[compact]["compaction"] == {"before_tokens": 42000, "after_tokens": 3000}


def test_last_event_id_is_where_the_stream_picks_up(client, tmp_path):
    db = client.state.db
    ids = make_session(db, tmp_path, 3)
    out = client.get("/api/sessions/s_long/turns").json()
    seen = max(e["id"] for e in db.list_session_events("s_long"))
    assert out["last_event_id"] >= seen
    # 从这个编号往后订阅，拿到的只有之后的新事件，不回放历史
    new = db.add_event(ids[-1], "status", {"status": "succeeded"})
    assert [e["id"] for e in db.list_session_events("s_long", out["last_event_id"])] == [new["id"]]


def test_an_empty_session_has_no_turns(client, tmp_path):
    client.state.db.insert_session("s_empty", str(tmp_path), "chat")
    out = client.get("/api/sessions/s_empty/turns").json()
    assert out["items"] == [] and out["remaining"] == 0 and out["last_event_id"] >= 0
