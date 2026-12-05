"""Scheduled tasks: cron parsing, creation rules, firing into the session."""

import random
import time
from datetime import datetime

import pytest

from conftest import FakeLLM
from mrouteagent.agent import Agent, load_settings, session_options
from mrouteagent.scheduler import Scheduler
from mrouteagent.schedules import (MAX_PER_SESSION, ScheduleLimit, create_schedule,
                               cron_next, describe, fire_due, list_schedules,
                               next_run, schedule_tools)
from mrouteagent.tasks import TaskManager
from mrouteagent.tools.base import ToolContext, ToolError


# -- cron parsing -----------------------------------------------------------

def ts(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


async def test_cron_next_picks_the_first_matching_minute():
    # 2026-11-13 is a Friday; 9:00 has passed, so the next 0 9 * * 1-5 is Monday.
    assert datetime.fromtimestamp(cron_next("0 9 * * 1-5", ts("2026-11-13 10:00"))).strftime(
        "%Y-%m-%d %H:%M %a") == "2026-11-16 09:00 Mon"
    # Before it on the same day, today works.
    assert datetime.fromtimestamp(cron_next("30 8 * * *", ts("2026-11-13 08:00"))).strftime(
        "%Y-%m-%d %H:%M") == "2026-11-13 08:30"
    # Step and list, dow 7 folds into 0 (Sunday).
    assert datetime.fromtimestamp(cron_next("*/15 9-17 * * *", ts("2026-11-13 09:10"))).strftime(
        "%H:%M") == "09:15"
    assert datetime.fromtimestamp(cron_next("0 9 * * 7", ts("2026-11-13 10:00"))).strftime(
        "%a") == "Sun"
    # Both day fields restricted: either one fires (Vixie behaviour).
    assert datetime.fromtimestamp(cron_next("0 0 13 * 1", ts("2026-11-01 00:01"))).strftime(
        "%Y-%m-%d") in ("2026-11-02", "2026-11-13")  # first Monday (2nd) or the 13th


async def test_cron_rejects_bad_expressions():
    for expr in ("0 9 * *", "61 * * * *", "0 25 * * *", "a b c d e", "0 0 31 2 *"):
        with pytest.raises(ValueError):
            cron_next(expr, ts("2026-11-13 10:00"))


def test_next_run_for_each_kind():
    now = ts("2026-11-13 10:00")
    assert next_run("cron", cron="0 9 * * *", after=now) == ts("2026-11-14 09:00")
    assert next_run("once", at=ts("2026-11-20 08:00"), after=now) == ts("2026-11-20 08:00")
    # Interval anchors to its previous due time when that is still ahead.
    assert next_run("interval", interval_s=3600, after=now, previous=now + 1800) == now + 5400
    # ...but never stacks a backlog: from a long past due time it goes from now.
    assert next_run("interval", interval_s=3600, after=now, previous=now - 7200) == now + 3600
    with pytest.raises(ValueError):
        next_run("interval", interval_s=30)


# -- creation ---------------------------------------------------------------

async def test_create_validates_and_counts_the_limit(db, tmp_path):
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client()))
    sid = tm.create_session(str(tmp_path))
    row = create_schedule(db, sid, "提醒喝水", "cron", cron="0 9 * * *")
    assert row["id"].startswith("sch_") and row["next_run"] > time.time()
    assert describe(row) == "cron 0 9 * * *"
    with pytest.raises(ValueError):
        create_schedule(db, sid, "x", "cron", cron="broken")
    with pytest.raises(ValueError):
        create_schedule(db, sid, "x", "once", at="2020-01-01 09:00")  # in the past
    with pytest.raises(ValueError):
        create_schedule(db, sid, "", "cron", cron="0 9 * * *")
    for i in range(MAX_PER_SESSION - 1):
        create_schedule(db, sid, f"任务{i}", "interval", interval_s=60)
    with pytest.raises(ScheduleLimit):
        create_schedule(db, sid, "再多一个", "interval", interval_s=60)
    # Another session is unaffected: the limit is per session.
    sid2 = tm.create_session(str(tmp_path))
    create_schedule(db, sid2, "那边照样能建", "interval", interval_s=60)


# -- firing -----------------------------------------------------------------

async def test_fire_sends_into_the_session_and_reschedules(db, tmp_path):
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client()))
    sid = tm.create_session(str(tmp_path))
    now = time.time()
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, cron, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_a', ?, '检查部署', 'cron', '0 9 * * *', NULL, 1, ?, ?)", (sid, now - 1, now))
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, cron, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_b', ?, '一次性', 'once', '', NULL, 1, ?, ?)", (sid, now - 1, now))
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, cron, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_c', ?, '关着的', 'cron', '0 9 * * *', NULL, 0, ?, ?)", (sid, now - 1, now))
    sent: list[tuple] = []
    fired = fire_due(db, lambda s, text, caller: sent.append((s, text, caller)))
    assert sorted(fired) == ["sch_a", "sch_b"]
    assert sent[0][0] == sid and sent[0][2] == "schedule"
    assert sent[0][1].startswith("[定时任务 sch_a]") and "检查部署" in sent[0][1]
    # The cron row got a future next_run and a fired stamp; the once row is gone;
    # the disabled row was not touched.
    a = db.one("SELECT * FROM schedules WHERE id = 'sch_a'")
    assert a["next_run"] > now and a["last_fired_at"] is not None
    assert db.one("SELECT * FROM schedules WHERE id = 'sch_b'") is None
    assert db.one("SELECT next_run FROM schedules WHERE id = 'sch_c'")[ "next_run"] == now - 1


async def test_fire_skips_a_backlog_and_drops_rows_of_dead_sessions(db, tmp_path):
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client()))
    sid = tm.create_session(str(tmp_path))
    now = time.time()
    # An interval task that went overdue many periods ago fires once, not 50 times.
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_x', ?, '每分钟', 'interval', 60, 1, ?, ?)", (sid, now - 3000, now - 3600))
    sent = []
    fire_due(db, lambda s, text, caller: sent.append(text))
    assert len(sent) == 1
    assert db.one("SELECT next_run FROM schedules WHERE id = 'sch_x'")["next_run"] >= now + 60
    # A row whose session is in the recycle bin is dropped instead of firing.
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_y', ?, '没人', 'interval', 60, 1, ?, ?)", (sid, now - 1, now))
    await tm.delete_session(sid)  # takes its schedules along; use another session to keep one firing
    sid2 = tm.create_session(str(tmp_path))
    db.execute("INSERT INTO schedules(id, session_id, prompt, kind, interval_s, enabled, next_run, created_at) "
               "VALUES('sch_z', ?, '还在', 'interval', 60, 1, ?, ?)", (sid2, now - 1, now))
    assert fire_due(db, lambda s, text, caller: None) == ["sch_z"]
    assert db.one("SELECT * FROM schedules WHERE id = 'sch_y'") is None


async def test_deleting_the_session_takes_its_schedules(db, tmp_path):
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client()))
    sid = tm.create_session(str(tmp_path))
    create_schedule(db, sid, "提醒", "interval", interval_s=60)
    assert len(list_schedules(db, sid)) == 1
    await tm.delete_session(sid)
    assert list_schedules(db, sid) == []


# -- the model's tools --------------------------------------------------------

def agent_with(db):
    return Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client())


async def test_tools_act_on_the_turns_session(db, tmp_path):
    tm = TaskManager(db, agent_with(db))
    sid = tm.create_session(str(tmp_path))
    ctx = ToolContext(cwd=str(tmp_path), settings=load_settings(db), manager=tm,
                      task={"session_id": sid})
    tools = {t.name: t for t in schedule_tools(db)}
    out = await tools["schedule_create"].handler(
        {"prompt": "提醒喝水", "kind": "cron", "cron": "0 9 * * *"}, ctx)
    assert "已创建定时任务" in out and "sch_" in out
    assert "提醒喝水" not in out and "\n" not in out  # the prompt is not echoed back
    listing = await tools["schedule_list"].handler({}, ctx)
    assert "0 9 * * *" in listing
    sid_out = listing.split("sch_", 1)[1][:8]
    assert (await tools["schedule_delete"].handler({"id": "sch_" + sid_out}, ctx)) == "已删除。"
    with pytest.raises(ToolError):
        await tools["schedule_delete"].handler({"id": "sch_nope"}, ctx)
    for i in range(MAX_PER_SESSION):
        await tools["schedule_create"].handler(
            {"prompt": f"t{i}", "kind": "interval", "interval_s": 60}, ctx)
    with pytest.raises(ToolError) as e:
        await tools["schedule_create"].handler(
            {"prompt": "超了", "kind": "interval", "interval_s": 60}, ctx)
    assert "上限" in str(e.value)


async def test_tools_only_serve_chat_sessions(db, tmp_path):
    tm = TaskManager(db, agent_with(db))
    chat = tm.create_session(str(tmp_path), source="chat")
    task_session = tm.create_session(str(tmp_path), source="panel")
    settings = load_settings(db)
    for sid, want in ((chat, True), (task_session, False)):
        session = db.get_session(sid)
        handlers, _ = agent_with(db).toolset(session, settings, ToolContext(cwd=str(tmp_path), settings=settings))
        assert ("schedule_create" in handlers) == want, (sid, want)
    # And the session switch hides them for chat too.
    opts = session_options(db.get_session(chat))
    opts["schedules"] = False
    db.update_session(chat, options=__import__("json").dumps(opts, ensure_ascii=False))
    handlers, _ = agent_with(db).toolset(db.get_session(chat), settings,
                                         ToolContext(cwd=str(tmp_path), settings=settings))
    assert "schedule_create" not in handlers
