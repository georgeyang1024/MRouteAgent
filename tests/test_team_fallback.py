"""团队成员会话的模型死路回退（ADR 0128）：

- 成员会话（含成员派出的带 team_group_id 的子任务）在并发堵塞、钉死重试耗尽、
  自动轮换预算耗尽时，一轮内最多一次改用团队（父群）会话正在选用的模型；
- 非团队会话/任务、父群不存在/已删/模型不可用/并发满、vision 不兼容时不回退，
  失败文案在原有基础上注明原因（非团队文案与改动前逐字一致）；
- 回退事件复用 failover/model_busy 并带 team_fallback/team；统计记实际模型，
  last_model_id 与成员会话的 model_id/auto_order 不被改写，回退解析不写冷却。
"""

from __future__ import annotations

import asyncio
import json
import random
import time

import httpx
import pytest

from conftest import FakeLLM, add_model, sse
from mrouteagent import agent as agent_mod
from mrouteagent.agent import Agent, TaskFailed, TeamModelFallback
from mrouteagent.scheduler import Scheduler

SUMMARY = ("## Goal\ndo it\n## Decisions\nuse bash\n## Progress\nchecked\n## Blockers\nnone\n"
           "## Evidence\nx is 1\n## Files\nf.txt:1-2\n## To do\nfinish")


def make(db, fake, seed=0):
    return Agent(db, Scheduler(db, random.Random(seed)), None, fake.client())


def add_team(db, tmp_path, gid="g_team", **fields):
    db.insert_session(gid, str(tmp_path), "team", "agent team")
    if fields:
        db.update_session(gid, **fields)
    return gid


def add_member(db, tmp_path, gid, sid="s_member", **fields):
    db.insert_session(sid, str(tmp_path), "chat", "member")
    fields = {"team_id": gid, **fields}
    db.update_session(sid, **fields)
    return sid


async def run_turn(agent, task_id, session_id, cwd, instruction="do it", mode="chat", **task_fields):
    agent.db.insert_task(task_id, instruction, str(cwd), "panel", session_id, mode, **task_fields)
    events = []
    try:
        result = await agent.run(agent.db.get_task(task_id),
                                 lambda t, d: t != "delta" and events.append((t, d)))
    except TaskFailed as e:
        return e, events
    return result, events


def of(events, name):
    return [d for t, d in events if t == name]


def types(events):
    return [t for t, _ in events]


# -- TeamModelFallback 解析矩阵 / Scheduler.pick_free --------------------------

def test_scheduler_pick_free_filters_exclude_context_and_slots(db):
    a = add_model(db, "a", tier=1, context_window=1000, concurrency=1)
    b = add_model(db, "b", tier=2, context_window=100_000)
    s = Scheduler(db)
    assert s.pick_free()["id"] == a
    assert s.pick_free(exclude_ids={a})["id"] == b
    assert s.pick_free(context_needed=50_000)["id"] == b
    assert s.take(db.get_model(a))
    assert s.pick_free()["id"] == b  # a is at its cap
    assert s.pick_free(exclude_ids={b}) is None
    s.release(db.get_model(a))
    assert s.pick_free()["id"] == a


def test_fallback_ineligible_outside_a_team(db, tmp_path):
    agent = make(db, FakeLLM({}))
    db.insert_session("s_plain", str(tmp_path), "chat", "plain")
    session = db.get_session("s_plain")
    fb = TeamModelFallback(agent, {"mode": "chat"}, session)
    assert fb.group_id == "" and fb.take() is None and fb.note() == ""
    # 普通任务：没有 team_group_id，或会话本身不是任务会话/来自接入
    db.insert_session("s_task", str(tmp_path), "panel", "task")
    task_session = db.get_session("s_task")
    assert TeamModelFallback(agent, {"mode": "task", "meta": "{}"}, task_session).group_id == ""
    fb = TeamModelFallback(agent, {"mode": "task", "meta": json.dumps({"team_group_id": "g1"})},
                           {**task_session, "ext_source": "dingtalk"})
    assert fb.group_id == ""
    # chat / team 会话上的 task 轮也不按子任务规则参与
    fb = TeamModelFallback(agent, {"mode": "task", "meta": json.dumps({"team_group_id": "g1"})},
                           {**task_session, "source": "chat"})
    assert fb.group_id == ""


def test_fallback_requires_a_live_team_group(db, tmp_path):
    p = add_model(db, "p")
    agent = make(db, FakeLLM({}))
    add_member(db, tmp_path, "g_missing", sid="s1")
    fb = TeamModelFallback(agent, {"mode": "chat"}, db.get_session("s1"))
    assert fb.take() is None and "no longer exists" in fb.reason
    assert "Team model fallback unavailable: the team conversation no longer exists." in fb.note()

    add_team(db, tmp_path, "g_del", model_id=p)
    db.update_session("g_del", deleted_at=time.time())
    add_member(db, tmp_path, "g_del", sid="s2")
    fb = TeamModelFallback(agent, {"mode": "chat"}, db.get_session("s2"))
    assert fb.take() is None and "was deleted" in fb.reason

    db.insert_session("g_chat", str(tmp_path), "chat", "not a team")
    add_member(db, tmp_path, "g_chat", sid="s3")
    fb = TeamModelFallback(agent, {"mode": "chat"}, db.get_session("s3"))
    assert fb.take() is None and "not a team" in fb.reason


def test_fallback_pinned_model_rules(db, tmp_path):
    agent = make(db, FakeLLM({}))
    p = add_model(db, "p", tier=1, concurrency=1)
    off = add_model(db, "off", enabled=False)
    cool = add_model(db, "cool", tier=2)
    Scheduler(db).mark_failed(cool, "boom")
    add_team(db, tmp_path, "g", model_id=p)
    add_member(db, tmp_path, "g", sid="s")
    session = db.get_session("s")

    def fb():
        return TeamModelFallback(agent, {"mode": "chat"}, session)

    assert fb().take()["id"] == p
    f = fb()
    assert f.take(vision=True) is None and "does not take images" in f.reason
    db.execute("UPDATE models SET vision = 1 WHERE id = ?", (p,))
    assert fb().take(vision=True)["id"] == p

    db.update_session("g", model_id=off)
    f = fb()
    assert f.take() is None and "disabled or cooling down" in f.reason
    db.update_session("g", model_id=cool)
    f = fb()
    assert f.take() is None and "disabled or cooling down" in f.reason
    db.update_session("g", model_id=999999)
    f = fb()
    assert f.take() is None and "no longer exists" in f.reason

    db.update_session("g", model_id=p)
    f = fb()
    assert f.take(exclude_ids={p}) is None and "already tried" in f.reason
    assert agent.scheduler.take(db.get_model(p))
    f = fb()
    assert f.take() is None and "concurrency limit" in f.reason
    agent.scheduler.release(db.get_model(p))

    f = fb()
    assert f.take()["id"] == p and f.used  # 一轮最多一次
    assert f.take() is None and "already used" in f.reason
    assert "already used" in f.note()


def test_fallback_auto_group_uses_its_order_and_filters(db, tmp_path):
    agent = make(db, FakeLLM({}))
    low = add_model(db, "low", tier=1)
    high = add_model(db, "high", tier=9, concurrency=1)
    add_team(db, tmp_path, "g", auto_order="high")
    add_member(db, tmp_path, "g", sid="s")
    session = db.get_session("s")

    def fb():
        return TeamModelFallback(agent, {"mode": "chat"}, session)

    assert fb().take()["id"] == high  # 父群自己选的顺序
    db.update_session("g", auto_order="low")
    assert fb().take()["id"] == low
    db.update_session("g", auto_order="bogus")
    assert fb().take()["id"] == low  # 非法值回退 model_sort_chat（本测试 fixture 为 low）
    f = fb()
    assert f.take(exclude_ids={low})["id"] == high

    db.execute("UPDATE models SET context_window = 1000 WHERE id = ?", (low,))
    assert fb().take(context_needed=5000)["id"] == high

    assert agent.scheduler.take(db.get_model(high))
    f = fb()
    assert f.take(exclude_ids={low}) is None and "free concurrency slot" in f.reason
    agent.scheduler.release(db.get_model(high))

    f = fb()
    assert f.take(exclude_ids={low, high}) is None
    assert "no team model is enabled" in f.reason


# -- 钉死模型失败回退（AC1） ----------------------------------------------------

async def test_member_pinned_failure_falls_back_to_team_model(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    good = add_model(db, "good", tier=2)
    gid = add_team(db, tmp_path, model_id=good)
    sid = add_member(db, tmp_path, gid, model_id=bad, last_model_id=bad)
    db.set_setting("pinned_model_retries", 1)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("team answer")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path)
    assert result == "team answer"
    assert [r["model"] for r in fake.requests] == ["bad", "bad", "good"]
    assert of(events, "failover") == [{"from": "fake/bad", "to": "fake/good",
                                       "team_fallback": True, "team": gid}]
    assert [d["model"] for d in of(events, "llm_call")] == ["fake/good"]
    assert json.loads(db.get_task("t1")["models"]) == ["fake/bad", "fake/good"]
    assert db.get_model(bad)["cooldown_until"] > time.time()
    assert db.get_model(good)["cooldown_until"] == 0
    # 回退只影响这一轮：成员会话持久化的选择与 last_model_id 都不被改写
    member = db.get_session(sid)
    assert member["model_id"] == bad and member["auto_order"] is None
    assert member["last_model_id"] == bad
    assert db.get_session(gid)["model_id"] == good


async def test_non_team_pinned_failure_message_is_unchanged(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    add_model(db, "good", tier=2)
    db.insert_session("s_plain", str(tmp_path), "chat", "plain")
    db.update_session("s_plain", model_id=bad)
    db.set_setting("pinned_model_retries", 1)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("wrong")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", "s_plain", tmp_path)
    assert isinstance(result, TaskFailed)
    text = str(result)
    assert text.startswith("The pinned model fake/bad failed 2 times; this turn stopped. Last error:")
    assert "Team model fallback" not in text
    assert [r["model"] for r in fake.requests] == ["bad", "bad"]
    assert "failover" not in types(events)


async def test_non_team_task_pinned_failure_never_falls_back(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    add_model(db, "good", tier=2)
    db.insert_session("s_task", str(tmp_path), "panel", "task")
    db.update_session("s_task", model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("wrong")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", "s_task", tmp_path, mode="task")
    assert isinstance(result, TaskFailed)
    assert "Team model fallback" not in str(result)
    assert [r["model"] for r in fake.requests] == ["bad"]


async def test_member_delegated_subtask_falls_back_to_team_model(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    good = add_model(db, "good", tier=2)
    gid = add_team(db, tmp_path, model_id=good)
    db.insert_session("s_sub", str(tmp_path), "subtask", "sub")
    db.update_session("s_sub", model_id=bad)
    db.set_setting("pinned_model_retries", 1)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("subtask answer")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", "s_sub", tmp_path, mode="task",
                                    meta={"team_group_id": gid})
    assert result == "subtask answer"
    assert [r["model"] for r in fake.requests] == ["bad", "bad", "good"]
    assert of(events, "failover") == [{"from": "fake/bad", "to": "fake/good",
                                       "team_fallback": True, "team": gid}]
    assert json.loads(db.get_task("t1")["models"]) == ["fake/bad", "fake/good"]


async def test_same_pinned_failure_in_a_task_or_chat_without_team_meta_stays_failed(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    add_model(db, "good", tier=2)
    gid = add_team(db, tmp_path, model_id=add_model(db, "team-good", tier=3))
    db.insert_session("s_sub", str(tmp_path), "subtask", "sub")
    db.update_session("s_sub", model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("wrong")], "team-good": [sse("wrong")]})
    agent = make(db, fake)

    # 子任务没有 team_group_id：即使本机存在某个团队也不回退
    result, _ = await run_turn(agent, "t1", "s_sub", tmp_path, mode="task")
    assert isinstance(result, TaskFailed) and "Team model fallback" not in str(result)
    assert [r["model"] for r in fake.requests] == ["bad"]
    assert db.get_session(gid)["id"] == gid


# -- 并发堵塞回退（AC2） --------------------------------------------------------

async def test_member_pinned_busy_falls_back_to_team_model(db, tmp_path):
    a = add_model(db, "a", tier=1, concurrency=1)
    p = add_model(db, "p", tier=2)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid, model_id=a)
    fake = FakeLLM({"a": [sse("never")], "p": [sse("done on team")]})
    agent = make(db, fake)
    assert agent.scheduler.take(db.get_model(a))  # a 已满
    try:
        result, events = await run_turn(agent, "t1", sid, tmp_path)
    finally:
        agent.scheduler.release(db.get_model(a))
    assert result == "done on team"
    assert [r["model"] for r in fake.requests] == ["p"]
    assert of(events, "model_busy") == [{"from": "fake/a", "to": "fake/p",
                                         "team_fallback": True, "team": gid}]
    assert "model_wait" not in types(events)
    assert "model_failed" not in types(events) and "failover" not in types(events)
    assert db.get_model(a)["cooldown_until"] == 0
    assert json.loads(db.get_task("t1")["models"]) == ["fake/a", "fake/p"]


async def test_member_busy_parent_full_keeps_waiting_in_place(db, tmp_path):
    a = add_model(db, "a", tier=1, concurrency=1)
    p = add_model(db, "p", tier=2, concurrency=1)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid, model_id=a)
    fake = FakeLLM({"a": [sse("done on a")], "p": [sse("never")]})
    agent = make(db, fake)
    assert agent.scheduler.take(db.get_model(a))
    assert agent.scheduler.take(db.get_model(p))  # 父群模型也满：不切换，按 ADR 0102 原地等
    events = []
    db.insert_task("t1", "do it", str(tmp_path), "panel", sid, "chat")

    async def go():
        return await agent.run(db.get_task("t1"),
                               lambda t, d: t != "delta" and events.append((t, d)))

    runner = asyncio.create_task(go())
    for _ in range(200):
        if any(t == "model_wait" for t in types(events)):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the member never waited for its pinned model")
    assert not runner.done()
    agent.scheduler.release(db.get_model(a))
    result = await asyncio.wait_for(runner, 5)
    agent.scheduler.release(db.get_model(p))
    assert result == "done on a"
    assert [r["model"] for r in fake.requests] == ["a"]
    assert "model_busy" not in types(events) and "failover" not in types(events)
    assert db.get_model(a)["cooldown_until"] == 0 and db.get_model(p)["cooldown_until"] == 0
    assert json.loads(db.get_task("t1")["models"]) == ["fake/a"]


# -- 自动模式全失败回退（AC3） --------------------------------------------------

async def test_member_automatic_all_failed_falls_back_to_team_model(db, tmp_path):
    a = add_model(db, "a", tier=1)
    b = add_model(db, "b", tier=2)
    p = add_model(db, "p", tier=3)
    db.set_setting("auto_failover_models", 2)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid)  # 自动模式（无钉死）
    fake = FakeLLM({"a": [httpx.Response(500)], "b": [httpx.Response(500)], "p": [sse("team done")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path)
    assert result == "team done"
    assert [r["model"] for r in fake.requests] == ["a", "b", "p"]
    assert of(events, "failover") == [
        {"from": "fake/a", "to": "fake/b"},
        {"from": "fake/b", "to": "fake/p", "team_fallback": True, "team": gid},
    ]
    assert db.get_model(p)["cooldown_until"] == 0
    assert json.loads(db.get_task("t1")["models"]) == ["fake/a", "fake/b", "fake/p"]


async def test_member_automatic_team_fallback_happens_only_once(db, tmp_path):
    a = add_model(db, "a", tier=1)
    b = add_model(db, "b", tier=2)
    p = add_model(db, "p", tier=3)
    db.set_setting("auto_failover_models", 2)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid)
    fake = FakeLLM({"a": [httpx.Response(500)], "b": [httpx.Response(500)],
                    "p": [httpx.Response(503)]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path)
    assert isinstance(result, TaskFailed)
    text = str(result)
    assert "No further model is available for this turn (3/2 tried)." in text
    assert "Team model fallback was already used this turn." in text
    assert "Last error from fake/p:" in text
    assert [r["model"] for r in fake.requests] == ["a", "b", "p"]
    assert [d for t, d in events if t == "failover"][-1] == {
        "from": "fake/b", "to": "fake/p", "team_fallback": True, "team": gid}
    assert db.get_model(p)["cooldown_until"] > time.time()  # 真实失败按原规则冷却


async def test_member_automatic_parent_unavailable_fails_with_reason(db, tmp_path):
    a = add_model(db, "a", tier=1)
    b = add_model(db, "b", tier=2)
    db.set_setting("auto_failover_models", 2)
    gid = add_team(db, tmp_path, auto_order="low")  # 父群自动：候选只有 a、b（a、b 都会失败）
    sid = add_member(db, tmp_path, gid, auto_order="low")
    fake = FakeLLM({"a": [httpx.Response(500)], "b": [httpx.Response(500)]})
    agent = make(db, fake)

    result, _ = await run_turn(agent, "t1", sid, tmp_path)
    assert isinstance(result, TaskFailed)
    text = str(result)
    assert "No further model is available for this turn (2/2 tried)." in text
    assert "Team model fallback unavailable:" in text
    assert [r["model"] for r in fake.requests] == ["a", "b"]


# -- 父群模型同样不可用 / AC4 兜底 ----------------------------------------------

async def test_member_fallback_unavailable_when_team_model_is_full(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    p = add_model(db, "p", tier=2, concurrency=1)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "p": [sse("never")]})
    agent = make(db, fake)
    assert agent.scheduler.take(db.get_model(p))  # 父群模型并发满
    try:
        result, events = await run_turn(agent, "t1", sid, tmp_path)
    finally:
        agent.scheduler.release(db.get_model(p))
    assert isinstance(result, TaskFailed)
    text = str(result)
    assert "this turn stopped. Team model fallback unavailable: " in text
    assert "the team's pinned model is at its concurrency limit." in text
    assert "Last error:" in text
    assert [r["model"] for r in fake.requests] == ["bad"]
    assert "failover" not in types(events)


async def test_member_fallback_unavailable_when_team_model_cools(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    p = add_model(db, "p", tier=2)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "p": [sse("never")]})
    agent = make(db, fake)

    Scheduler(db).mark_failed(p, "boom")
    result, _ = await run_turn(agent, "t1", sid, tmp_path)
    assert isinstance(result, TaskFailed)
    assert "the team's pinned model is disabled or cooling down." in str(result)
    assert [r["model"] for r in fake.requests] == ["bad"]


async def test_member_fallback_unavailable_when_team_is_deleted(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    p = add_model(db, "p", tier=2)
    gid = add_team(db, tmp_path, model_id=p)
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    db.update_session(gid, deleted_at=time.time())
    fake = FakeLLM({"bad": [httpx.Response(500)], "p": [sse("never")]})
    agent = make(db, fake)

    result, _ = await run_turn(agent, "t1", sid, tmp_path)
    assert isinstance(result, TaskFailed)
    assert "the team conversation was deleted." in str(result)
    assert [r["model"] for r in fake.requests] == ["bad"]


async def test_member_vision_message_cannot_fall_back_to_non_vision_team_model(db, tmp_path):
    bad = add_model(db, "bad", tier=1)
    p = add_model(db, "p", tier=2)
    db.execute("UPDATE models SET vision = 1 WHERE id = ?", (bad,))
    gid = add_team(db, tmp_path, model_id=p)  # p 不能看图
    sid = add_member(db, tmp_path, gid, model_id=bad, options=json.dumps({"vision": True}))
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "p": [sse("never")]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path, attachments=["0123456789abcdef.png"])
    assert isinstance(result, TaskFailed)
    assert "the team's pinned model does not take images." in str(result)
    assert [r["model"] for r in fake.requests] == ["bad"]
    assert "failover" not in types(events)


# -- 压缩路径（_compact / _compact_session） -----------------------------------

async def test_in_place_compaction_failure_falls_back_to_team_model(db, tmp_path):
    bad = add_model(db, "bad", tier=1, context_window=100_000)
    good = add_model(db, "good", tier=2, context_window=200_000)
    gid = add_team(db, tmp_path, model_id=good)
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({
        "bad": [sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo x"}}],
                    usage={"prompt_tokens": 85_000, "completion_tokens": 200}),
                httpx.Response(500)],
        "good": [sse(SUMMARY), sse("done on good")],
    })
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path)
    assert result == "done on good"
    assert [r["model"] for r in fake.requests] == ["bad", "bad", "good", "good"]
    assert of(events, "failover") == [{"from": "fake/bad", "to": "fake/good",
                                       "team_fallback": True, "team": gid}]
    comp = of(events, "compaction")
    assert len(comp) == 1 and comp[0]["model"] == "fake/good" and comp[0]["summary"] == SUMMARY
    assert json.loads(db.get_task("t1")["models"]) == ["fake/bad", "fake/good"]
    assert db.get_model(bad)["cooldown_until"] > time.time()
    assert db.get_model(good)["cooldown_until"] == 0


async def test_compaction_failure_unavailable_team_model_keeps_the_reason(db, tmp_path):
    bad = add_model(db, "bad", tier=1, context_window=100_000)
    gid = "g_missing"
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo x"}}],
                               usage={"prompt_tokens": 85_000, "completion_tokens": 200}),
                           httpx.Response(500)]})
    agent = make(db, fake)

    result, _ = await run_turn(agent, "t1", sid, tmp_path)
    assert isinstance(result, TaskFailed)
    text = str(result)
    assert "the summary was not written. Team model fallback unavailable: " in text
    assert "the team conversation no longer exists." in text
    assert "Last error:" in text
    assert [r["model"] for r in fake.requests] == ["bad", "bad"]


async def test_manual_compaction_falls_back_to_team_model(db, tmp_path):
    bad = add_model(db, "bad", tier=1, context_window=100_000)
    good = add_model(db, "good", tier=2, context_window=100_000)
    gid = add_team(db, tmp_path, model_id=good)
    sid = add_member(db, tmp_path, gid, model_id=bad)
    db.update_session(sid, messages=json.dumps([{"role": "user", "content": "x" * 60_000}]))
    db.set_setting("pinned_model_retries", 0)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse(SUMMARY)]})
    agent = make(db, fake)

    result, events = await run_turn(agent, "t1", sid, tmp_path, mode="compact")
    assert result == SUMMARY
    assert [r["model"] for r in fake.requests] == ["bad", "good"]
    assert of(events, "failover") == [{"from": "fake/bad", "to": "fake/good",
                                       "team_fallback": True, "team": gid}]
    saved = json.loads(db.get_session(sid)["messages"])
    assert len(saved) == 2 and SUMMARY in saved[0]["content"]
    assert json.loads(db.get_task("t1")["models"]) == ["fake/bad", "fake/good"]


# -- 端到端：群时间线得到 reply 而不是错误 notice（AC1 可见结果） -----------------

async def test_team_timeline_gets_a_reply_after_member_model_fallback(db, tmp_path):
    from mrouteagent.tasks import TaskManager, team_timeline_listener

    bad = add_model(db, "bad", tier=1)
    good = add_model(db, "good", tier=2)
    fake = FakeLLM({"bad": [httpx.Response(500)], "good": [sse("general answer")]})
    tm = TaskManager(db, make(db, fake))
    tm.listeners.append(team_timeline_listener(db, tm))
    db.set_setting("pinned_model_retries", 0)
    await tm.start()
    try:
        gid = tm.create_session(str(tmp_path), source="team", title="agent team")
        db.update_session(gid, model_id=good)
        general = tm.create_session(str(tmp_path))
        db.update_session(general, agent="", team_id=gid, model_id=bad, last_model_id=bad)
        receipt = tm.send(gid, "hi team")
        task = await tm.wait(receipt, 10)
        assert task is not None and task["status"] == "succeeded"
        assert task["result"] == "general answer"
        assert json.loads(task["models"]) == ["fake/bad", "fake/good"]
        rows = db.list_team_messages(gid)
        last = rows[-1]
        assert last["kind"] == "reply" and last["text"] == "general answer"
        assert all(r["kind"] != "notice" for r in rows)
    finally:
        await tm.stop()
