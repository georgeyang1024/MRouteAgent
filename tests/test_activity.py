"""A session's activity (ADR 0034): one list of its scheduled tasks, background
shells and the AgentTasks its turns started; the unstored `activity` event
that says the list changed; and the panel API a person cancels from."""

import asyncio
import random

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model
from mrouteagent import activity
from mrouteagent.agent import Agent
from mrouteagent.app import State, create_app
from mrouteagent.scheduler import Scheduler
from mrouteagent.schedules import create_schedule, delete_schedule, fire_due, set_schedule
from mrouteagent.tasks import TaskManager
from mrouteagent.tools import ToolContext
from mrouteagent.tools import bgshell


@pytest.fixture(autouse=True)
async def clean_registry():
    bgshell.reset()
    yield
    await bgshell.kill_all()


def manager(db) -> TaskManager:
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client()))


def drain(q: asyncio.Queue) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def trio():
    tools = bgshell.background_tools({})
    if not tools:
        pytest.skip("no shell on this platform can run in the background")
    prefix = tools[0].name[:-len("_background")]
    by_name = {t.name: t for t in tools}
    return by_name[f"{prefix}_background"], by_name[f"{prefix}_output"], prefix


async def test_scheduled_tasks_are_listed_and_announce_their_changes(db, tmp_path):
    tm = manager(db)
    sid = tm.create_session(str(tmp_path))
    other = tm.create_session(str(tmp_path))
    q, q_other = tm.subscribe(sid), tm.subscribe(other)

    row = create_schedule(db, sid, "提醒喝水", "cron", "0 9 * * *")
    events = drain(q)
    assert [e["type"] for e in events] == ["activity"]
    assert events[0]["id"] is None and events[0]["session_id"] == sid  # unstored, like streamed text
    assert drain(q_other) == []  # another session hears nothing

    snap = activity.snapshot(db, tm, sid)
    assert snap["count"] == 1
    item = snap["items"][0]
    assert (item["type"], item["id"], item["title"], item["status"], item["alive"]) == (
        "schedule", row["id"], "提醒喝水", "active", True)
    assert item["cron"] == "0 9 * * *" and item["next_run"]

    # Switched off (only the API can still do that): listed, not counted.
    set_schedule(db, row["id"], enabled=False)
    snap = activity.snapshot(db, tm, sid)
    assert snap["count"] == 0 and snap["items"][0]["status"] == "disabled"
    assert [e["type"] for e in drain(q)] == ["activity"]

    assert delete_schedule(db, row["id"])
    assert [e["type"] for e in drain(q)] == ["activity"]
    assert activity.snapshot(db, tm, sid) == {"items": [], "count": 0}


async def test_a_one_shot_that_fires_leaves_the_list_and_says_so(db, tmp_path):
    tm = manager(db)
    tm._stopping = True  # nothing runs: the fired message only has to be queued
    sid = tm.create_session(str(tmp_path))
    row = create_schedule(db, sid, "看一眼部署", "interval", interval_s=60)
    db.execute("UPDATE schedules SET kind = 'once', at = 1, next_run = 1 WHERE id = ?", (row["id"],))
    q = tm.subscribe(sid)
    assert fire_due(db, tm.send) == [row["id"]]
    assert "activity" in [e["type"] for e in drain(q)]
    assert activity.snapshot(db, tm, sid)["count"] == 0


async def test_background_shells_are_listed_peeked_and_killed(db, tmp_path):
    start, query, prefix = trio()
    tm = manager(db)
    sid = tm.create_session(str(tmp_path))
    q = tm.subscribe(sid)
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": sid})
    command = ("Write-Output shown; Start-Sleep -Seconds 30" if prefix == "powershell"
               else "echo shown; sleep 30")
    bid = (await start.handler({"command": command}, ctx)).splitlines()[0]
    assert [e["type"] for e in drain(q)] == ["activity"]

    snap = activity.snapshot(db, tm, sid)
    assert snap["count"] == 1
    item = snap["items"][0]
    assert (item["type"], item["id"], item["status"], item["alive"]) == ("shell", bid, "running", True)
    assert item["title"] == command  # as the model wrote it, not the argv

    for _ in range(100):  # a person looks at the output...
        peek = bgshell.peek(sid, bid)
        if "shown" in peek["output"]:
            break
        await asyncio.sleep(0.05)
    assert "shown" in peek["output"] and peek["status"] == "running"
    # ...and the model's own incremental query has lost nothing
    assert "shown" in await query.handler({"id": bid}, ctx)
    assert bgshell.peek(sid, "bg_nope") is None

    info = await bgshell.kill(sid, bid)
    assert info["status"] == "killed" and info["ended_at"]
    assert [e["type"] for e in drain(q)] == ["activity"]
    snap = activity.snapshot(db, tm, sid)
    # The record stays, with its state, for a dialog that had the row on screen.
    assert snap["count"] == 0 and snap["items"][0]["status"] == "killed" and not snap["items"][0]["alive"]
    assert "killed" in await query.handler({"id": bid}, ctx)  # the model learns it from its next query


async def test_a_shell_that_exits_by_itself_announces_it(db, tmp_path):
    start, _query, prefix = trio()
    tm = manager(db)
    sid = tm.create_session(str(tmp_path))
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": sid})
    bid = (await start.handler({"command": "exit 3"}, ctx)).splitlines()[0]
    q = tm.subscribe(sid)
    for _ in range(100):
        if bgshell.peek(sid, bid)["status"] != "running":
            break
        await asyncio.sleep(0.05)
    assert [e["type"] for e in drain(q)] == ["activity"]
    item = activity.snapshot(db, tm, sid)["items"][0]
    assert (item["status"], item["returncode"], item["alive"]) == ("exited", 3, False)


async def test_agent_tasks_a_turn_started_are_listed_until_they_end(db, tmp_path):
    tm = manager(db)
    tm._stopping = True  # keep everything queued: the list is about what has not ended
    sid = tm.create_session(str(tmp_path))
    parent = db.get_task(tm.send(sid, "分两路查"))
    q = tm.subscribe(sid)
    specs = [{"prompt": "查前端", "description": "前端", "timeout_s": None, "depends_on": []},
             {"prompt": "查后端", "description": "后端", "timeout_s": None, "depends_on": []}]
    receipts = tm.execute_batch(specs, str(tmp_path), caller="chat", parent=parent)
    assert "activity" in [e["type"] for e in drain(q)]

    snap = activity.snapshot(db, tm, sid)
    assert snap["count"] == 2
    assert {i["id"] for i in snap["items"]} == set(receipts)
    assert {(i["type"], i["status"], i["title"]) for i in snap["items"]} == {
        ("task", "queued", "前端"), ("task", "queued", "后端")}
    # The turn itself is not activity, nor are tasks of other sessions.
    assert parent["id"] not in {i["id"] for i in snap["items"]}
    assert activity.snapshot(db, tm, tm.create_session(str(tmp_path)))["count"] == 0

    tm.cancel(receipts[0])
    assert "activity" in [e["type"] for e in drain(q)]
    snap = activity.snapshot(db, tm, sid)
    assert [i["id"] for i in snap["items"]] == [receipts[1]] and snap["count"] == 1


async def test_the_list_is_newest_first_across_kinds(db, tmp_path):
    tm = manager(db)
    sid = tm.create_session(str(tmp_path))
    first = create_schedule(db, sid, "a", "interval", interval_s=60)
    second = create_schedule(db, sid, "b", "interval", interval_s=60)
    db.execute("UPDATE schedules SET created_at = 100 WHERE id = ?", (first["id"],))
    db.execute("UPDATE schedules SET created_at = 200 WHERE id = ?", (second["id"],))
    assert [i["id"] for i in activity.snapshot(db, tm, sid)["items"]] == [second["id"], first["id"]]


# -- the panel API -------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_api_lists_and_cancels(client, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    assert client.get(f"/api/sessions/{sid}/activity").json() == {"items": [], "count": 0}

    made = client.post(f"/api/sessions/{sid}/schedules",
                       json={"prompt": "提醒喝水", "kind": "interval", "interval_s": 60}).json()
    snap = client.get(f"/api/sessions/{sid}/activity").json()
    assert snap["count"] == 1 and snap["items"][0]["id"] == made["id"]

    assert client.delete(f"/api/schedules/{made['id']}").status_code == 200  # cancel = delete
    assert client.get(f"/api/sessions/{sid}/activity").json()["count"] == 0

    assert client.get(f"/api/sessions/{sid}/shells/bg_nope").status_code == 404
    assert client.post(f"/api/sessions/{sid}/shells/bg_nope/kill").status_code == 404
    assert client.get("/api/sessions/s_nope/activity").status_code == 404


def test_api_killing_a_shell_needs_the_token(client, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    bare = TestClient(client.app)
    assert bare.get(f"/api/sessions/{sid}/activity").status_code == 200  # reading is open
    assert bare.post(f"/api/sessions/{sid}/shells/bg_x/kill").status_code == 401


# -- the TUI's words -------------------------------------------------------------

def test_tui_lists_details_and_counts():
    pytest.importorskip("textual")
    view_mod = pytest.importorskip("mrouteagent_tui.view")
    items = [
        {"type": "task", "id": "rcpt_1", "title": "查前端", "instruction": "查前端的入口", "status": "running",
         "alive": True, "created_at": 990, "started_at": 995, "models": ["fake/m"]},
        {"type": "shell", "id": "bg_1", "title": "npm run dev", "status": "running", "alive": True,
         "created_at": 940, "ended_at": None, "returncode": None, "shell": "bash"},
        {"type": "shell", "id": "bg_0", "title": "make", "status": "exited", "alive": False,
         "created_at": 900, "ended_at": 910, "returncode": 2, "shell": "bash"},
        {"type": "schedule", "id": "sch_1", "title": "提醒喝水", "status": "disabled", "alive": False,
         "created_at": 800, "kind": "cron", "cron": "0 9 * * *", "next_run": None, "last_fired_at": None},
    ]
    listed = view_mod.activity_listed(items)
    assert [i["id"] for i in listed] == ["rcpt_1", "bg_1", "sch_1"]  # the ended shell is not listed
    text = view_mod.activity_overview(listed, now=1000)
    assert "2 个进行中" in text
    assert "1. [智能体] 查前端 · 运行中 · 已运行 5s" in text
    assert "2. [shell] npm run dev · 运行中 · 已运行 1m00s" in text
    assert "3. [定时] 提醒喝水 · 已停用 · cron 0 9 * * *" in text
    assert "没有正在进行" in view_mod.activity_overview([])

    detail = view_mod.activity_detail(items[1], {"command": "npm run dev", "status": "running", "started_at": 940,
                                                 "ended_at": None, "output": "ready on :5173", "truncated": False},
                                      now=1000)
    assert "npm run dev" in detail and "ready on :5173" in detail and "bg_1" in detail
    assert "查前端的入口" in view_mod.activity_detail(items[0], now=1000)
    # 模型显示口径（2026-12-27）：轮换 ≥2 次写次数，轮换 1 次只显示 开始 → 最终，单模型原样
    multi = {**items[0], "models": ["a/m1", "b/m2", "c/m3"]}
    assert "模型：a/m1 → 轮换 2 次 → c/m3" in view_mod.activity_detail(multi, now=1000)
    pair = {**items[0], "models": ["a/m1", "c/m3"]}
    assert "模型：a/m1 → c/m3 ·" in view_mod.activity_detail(pair, now=1000)
    single = {**items[0], "models": ["a/m1"]}
    assert "模型：a/m1 ·" in view_mod.activity_detail(single, now=1000)

    view = view_mod.SessionView()
    assert "后台活动" not in view.status_text(True)  # nothing alive: not shown
    view.activity_count = 2
    assert "后台活动 2" in view.status_text(True)
