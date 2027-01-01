import asyncio
import json
import os
import random
import re

import httpx
import pytest
from mcp import Client
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import INTERRUPTED, Agent
from mrouteagent.app import State, create_app
from mrouteagent.scheduler import Scheduler
from mrouteagent.mcp_server import McpFace
from mrouteagent.tasks import TaskManager, TurnNotInterruptible


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


def test_delegation_and_tool_description_split_handover_and_result_formats():
    from mrouteagent.defaults import DEFAULT_MODE_PROMPTS, DEFAULT_TOOL_DESCRIPTIONS, TOOL_PARAM_DESCRIPTIONS

    delegation = DEFAULT_MODE_PROMPTS["delegation"]
    tool = DEFAULT_TOOL_DESCRIPTIONS["submit_tasks"]
    handover = ("## Task and deliverable", "## Current state", "## Files and locations",
                "## Work requirements")
    for text in (delegation, tool):
        assert all(h in text for h in handover)
        assert all(g in text for g in ("what to do and what to report back",
                                       "the facts and current state already known here",
                                       "the relevant files and where they are",
                                       "must work under"))
        assert "omit it when the whole file is relevant" in text and "`path:12-20`" in text
        assert ("relative to" in text and "absolute paths for files" in text
                and "hint for where to start" in text)
    # The delegation section stays English; the tool description keeps the
    # Chinese aliases so the model recognises both names.
    assert not any("\u4e00" <= c <= "\u9fff" for c in delegation)
    assert "子 agent and 子智能体" in tool
    # The result shape is written once: in the tool description, beside the layout.
    assert all(h in tool for h in ("## Conclusion", "## Evidence")) and "no To do" in tool
    assert "## Conclusion" not in delegation and "To do" not in delegation
    # The prompt parameter names the field and points at the tool description
    # instead of handing the same layout to the model a second time.
    param = TOOL_PARAM_DESCRIPTIONS["prompt"]
    assert "Must be self-contained" in param and "tool description" in param
    assert not any(h in param for h in handover) and "## Conclusion" not in param
    assert "`path:12`" not in param


async def test_chat_turns_continue_one_history(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo 42"}}]),
        sse("The number is 42."),
        sse("Yes, still 42."),
    ]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "What does the command print?")
    assert (await tm.wait(first, 5))["status"] == "succeeded"
    second = tm.send(sid, "Are you sure?")
    assert (await tm.wait(second, 5))["result"] == "Yes, still 42."

    # the second turn saw the whole first turn, tool call and result included
    roles = [m["role"] for m in fake.requests[-1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    session = db.get_session(sid)
    assert session["title"] == "What does the command print?" and session["source"] == "chat"
    assert [m["role"] for m in json.loads(session["messages"])] == ["user", "assistant", "tool", "assistant", "user", "assistant"]
    assert [e["type"] for e in db.list_session_events(sid)].count("llm_call") == 3
    await tm.stop()


async def test_prompt_differs_only_in_the_mode_section(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    await tm.wait(tm.submit("from mcp", str(tmp_path)), 5)
    await tm.wait(tm.send(tm.create_session(str(tmp_path)), "from chat"), 5)
    task_prompt, chat_prompt = (r["messages"][0]["content"] for r in fake.requests)
    result_headings = ("## Conclusion", "## Evidence")
    assert "never ask for clarification" in task_prompt
    assert all(h in task_prompt for h in result_headings) and "## To do" not in task_prompt
    chat_mode = chat_prompt.split("<mode>")[1].split("</mode>")[0]
    assert "A person is talking with you" in chat_prompt and not any(h in chat_mode for h in result_headings)
    cut = lambda p: p.split("<mode>")[0] + p.split("</mode>")[1]
    # Outside <mode> the two prompts differ only by each mode's own tools:
    # the chat turn has the schedule tools, the task tools and the
    # parallel-tasks section; the MCP task is delegated and has none of those.
    import re as _re
    # each prompt names its own session in the memory section (ADR 0054)
    same_session = lambda p: _re.sub(r"/shared/[^/\s]+/", "/shared/{session_id}/",
                                     _re.sub(r"Session ID: \S+", "Session ID: {session_id}", p))
    cut_task = _re.sub(r"\n\n<caller_messages>.*?</caller_messages>", "", same_session(cut(task_prompt)), flags=_re.S)
    # the section sits between <parallel_tools> and whatever follows it (system
    # skills, when this machine has any); on a machine without system skills it
    # ends the prompt, so the removal keys on the blank line before it, not after
    cut_chat = _re.sub(r"\n\n<parallel_tasks>.*?</parallel_tasks>", "", same_session(cut(chat_prompt)), flags=_re.S)
    cut_chat = cut_chat.replace("schedule_create, schedule_list, schedule_delete, ", "")
    # an AgentTask gets no skills out of the box (ADR 0035); the conversation
    # lists whatever system skills this machine has
    cut_chat = _re.sub(r"\n<skills>.*?</skills>\n", "", cut_chat, flags=_re.S).replace("load_skill, ", "")
    assert "<skills>" not in task_prompt
    cut_chat = cut_chat.replace(", mcp__mrouteagent__submit_tasks, mcp__mrouteagent__wait, "
                                "mcp__mrouteagent__status, mcp__mrouteagent__cancel, "
                                "mcp__mrouteagent__generate_conclusion, mcp__mrouteagent__send_message", "")
    assert cut_task == cut_chat
    await tm.stop()


async def test_mcp_task_is_a_session_that_chat_can_continue(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("first answer"), sse("follow-up answer")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = tm.submit("investigate", str(tmp_path), "claude-code 2")
    await tm.wait(receipt, 5)
    sid = db.get_task(receipt)["session_id"]
    assert db.get_session(sid)["source"] == "mcp" and db.get_session(sid)["caller"] == "claude-code 2"
    await tm.wait(tm.send(sid, "and then?"), 5)
    assert [m["content"] for m in fake.requests[-1]["messages"][1:]] == ["investigate", "first answer", "and then?"]
    await tm.stop()


async def test_message_sent_during_a_turn_waits_for_it(db, tmp_path):
    add_model(db, "m")
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 30"}}])
    tm = manager(db, FakeLLM({"m": [slow, sse("carried on")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "go")
    for _ in range(200):
        if (tmp_path / "started").exists():
            break
        await asyncio.sleep(0.02)
    second = tm.send(sid, "and then this")
    assert tm.is_waiting(second)  # one turn at a time: it waits behind the running one
    tm.cancel(first)
    assert (await tm.wait(first, 5))["status"] == "cancelled"
    # the waiting turn starts when the running one ends, however it ends
    assert (await tm.wait(second, 5))["result"] == "carried on"
    assert not tm.is_waiting(second)
    await tm.stop()


async def test_chat_turn_talks_with_the_session_default_model(db, tmp_path):
    add_model(db, "cheap", tier=1)
    chosen = add_model(db, "chosen", tier=9)
    fake = FakeLLM({"chosen": [sse("from chosen")], "cheap": [sse("from cheap")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    db.update_session(sid, model_id=chosen)
    await tm.wait(tm.send(sid, "hello"), 5)
    assert [r["model"] for r in fake.requests] == ["chosen"]
    # an MCP task submitted afterwards keeps the regular tiers
    await tm.wait(tm.submit("a task", str(tmp_path)), 5)
    assert fake.requests[-1]["model"] == "cheap"
    await tm.stop()


async def test_cancelled_turn_leaves_a_history_the_next_turn_can_use(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 30"}}]),
        sse("continuing"),
    ]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "long job")
    for _ in range(200):
        if (tmp_path / "started").exists():
            break
        await asyncio.sleep(0.02)
    tm.cancel(first)
    assert (await tm.wait(first, 5))["status"] == "cancelled"
    assert (await tm.wait(tm.send(sid, "carry on"), 5))["result"] == "continuing"
    sent = fake.requests[-1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "user"]
    assert sent[3]["content"] == INTERRUPTED  # the unanswered tool call was closed
    await tm.stop()


async def test_streamed_text_reaches_subscribers_but_is_not_stored(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("hello world")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    q = tm.subscribe(sid)
    await tm.wait(tm.send(sid, "hi"), 5)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    deltas = [e for e in events if e["type"] == "delta"]
    assert "".join(e["data"]["text"] for e in deltas) == "hello world"
    assert all(e["id"] is None and e["session_id"] == sid for e in deltas)
    assert "delta" not in [e["type"] for e in db.list_session_events(sid)]
    await tm.stop()


async def test_live_stream_snapshot_tracks_partial_text_and_clears(db, tmp_path):
    """流式思考/回复的内存副本：累加到本轮调用结束，reset / llm_call / 终态清掉。"""
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("x")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    rid = tm.hold(sid, "think", caller="panel")
    tm.emit(rid, "delta", {"kind": "reasoning", "text": "先想"})
    tm.emit(rid, "delta", {"kind": "reasoning", "text": "一下"})
    tm.emit(rid, "delta", {"kind": "content", "text": "答"})
    assert tm.live_stream(rid) == {"content": "答", "reasoning": "先想一下"}
    tm.emit(rid, "delta", {"kind": "reset", "text": ""})
    assert tm.live_stream(rid) is None
    tm.emit(rid, "delta", {"kind": "reasoning", "text": "重来"})
    tm.emit(rid, "llm_call", {"model": "m"})
    assert tm.live_stream(rid) is None
    tm.emit(rid, "delta", {"kind": "content", "text": "半截"})
    tm.emit(rid, "status", {"status": "cancelled"})
    assert tm.live_stream(rid) is None
    await tm.stop()


async def test_delete_session_cancels_and_removes_everything(db, tmp_path):
    add_model(db, "m")
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 30"}}])
    tm = manager(db, FakeLLM({"m": [slow]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    receipt = tm.send(sid, "go")
    await asyncio.sleep(0.3)
    await tm.delete_session(sid)
    for _ in range(400):
        if not tm.running:
            break
        await asyncio.sleep(0.02)
    # The session moves to the recycle bin (deleted_at set); its rows survive.
    assert not tm.running and db.get_session(sid)["deleted_at"] is not None
    assert db.get_task(receipt)["status"] == "cancelled"
    async with Client(McpFace(db, tm).server) as client:
        r = await client.call_tool("status", {"ids": [receipt]})
        assert "cancelled" in r.content[0].text  # the row survives in the recycle bin
    await tm.stop()


def test_old_database_is_migrated_to_sessions(tmp_path):
    import sqlite3

    from mrouteagent.db import Database

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE tasks (id TEXT PRIMARY KEY, instruction TEXT NOT NULL, cwd TEXT NOT NULL,
          caller TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, result TEXT, error TEXT, created_at REAL NOT NULL,
          started_at REAL, finished_at REAL, models TEXT NOT NULL DEFAULT '[]', rounds INTEGER NOT NULL DEFAULT 0,
          tool_calls INTEGER NOT NULL DEFAULT 0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0);
        INSERT INTO tasks(id, instruction, cwd, status, result, created_at) VALUES('rcpt_old', 'old job', '/x', 'succeeded', 'done', 5.0);
    """)
    con.close()
    db = Database(path)
    task = db.get_task("rcpt_old")
    assert task["result"] == "done" and task["mode"] == "task"
    assert db.get_session(task["session_id"])["title"] == "old job"
    db.close()


# -- HTTP API ------------------------------------------------------------------
@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    state.agent.http = fake.client()
    # writes need the default access token, so the fixture client carries it everywhere
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.fake = fake
        yield c


def test_api_chat_flow(client, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    assert client.post("/api/sessions", json={"cwd": str(tmp_path / "nope")}).status_code == 400
    session = client.post("/api/sessions", json={"cwd": str(work)}).json()
    assert session["source"] == "chat" and session["tasks"] == [] and "messages" not in session
    sid = session["id"]
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "  "}).status_code == 400
    task_id = client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"}).json()["task_id"]
    for _ in range(100):
        got = client.get(f"/api/sessions/{sid}").json()
        if got["tasks"][0]["status"] == "succeeded":
            break
        import time
        time.sleep(0.05)
    assert got["title"] == "hello" and got["tasks"][0]["id"] == task_id and got["tasks"][0]["result"] == "hi there"
    listing = client.get("/api/sessions").json()
    assert listing["total"] == 1 and listing["items"][0]["turns"] == 1 and listing["items"][0]["status"] == "succeeded"
    assert client.get("/api/sessions?source=mcp").json()["total"] == 0
    assert client.get("/api/sessions?q=hello").json()["total"] == 1
    client.put(f"/api/sessions/{sid}", json={"title": "renamed"})
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "renamed"
    assert client.get("/api/fs/recent").json() == [str(work)]
    assert client.delete(f"/api/sessions/{sid}").json() == {"ok": True}
    assert client.get(f"/api/sessions/{sid}").status_code == 404


def test_fs_recent_excludes_a2a_and_remote_team_directories(tmp_path):
    from mrouteagent.app import State, create_app
    s = State(tmp_path / "data.db")
    c = TestClient(create_app(s))
    dirs = []
    for i in range(5):
        d = tmp_path / f"d{i}"
        d.mkdir()
        dirs.append(str(d))
    s.tasks.create_session(dirs[0], source="chat")
    s.tasks.create_session(dirs[1], source="a2a", caller="a2a:1")
    s.tasks.create_session(dirs[2], source="chat", caller="a2a:1")
    sid = s.tasks.create_session(dirs[3], source="chat")
    s.db.update_session(sid, team_id="s_group", agent="rem")
    s.db.create_remote_agent("rem", "http://remote.example", "1.0")
    s.tasks.create_session(dirs[4], source="chat")
    recent = c.get("/api/fs/recent").json()
    assert dirs[0] in recent and dirs[4] in recent
    assert dirs[1] not in recent and dirs[2] not in recent and dirs[3] not in recent
    s.db.close()


def test_api_session_model_choice(client, tmp_path):
    mid = client.get("/api/models").json()[0]["id"]
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    assert client.put(f"/api/sessions/{sid}", json={"model_id": 987654}).status_code == 400
    assert client.put(f"/api/sessions/{sid}", json={"model_id": mid}).json() == {"ok": True}
    assert client.get(f"/api/sessions/{sid}").json()["model_id"] == mid
    client.put(f"/api/sessions/{sid}", json={"title": "renamed"})  # a plain rename still works
    got = client.get(f"/api/sessions/{sid}").json()
    assert got["title"] == "renamed" and got["model_id"] == mid
    # choosing an automatic order releases the pin (ADR 0023: no 0/-1 sentinels)
    client.put(f"/api/sessions/{sid}", json={"auto_order": "usage"})
    got = client.get(f"/api/sessions/{sid}").json()
    assert got["model_id"] is None and got["auto_order"] == "usage"
    assert client.put(f"/api/sessions/{sid}", json={"model_id": 0}).status_code == 400
    assert client.put(f"/api/sessions/{sid}", json={"model_id": -1}).status_code == 400
    assert client.put(f"/api/sessions/{sid}", json={"auto_order": "bogus"}).status_code == 400
    assert client.put(f"/api/sessions/{sid}", json={"model_id": mid, "auto_order": "speed"}).status_code == 400
    client.put(f"/api/sessions/{sid}", json={"auto_order": "auto"})  # follow the system setting: NULL
    assert client.get(f"/api/sessions/{sid}").json()["auto_order"] is None


def test_api_global_default_model_is_gone(client):
    """The global default model setting no longer exists: no field to read, none to write."""
    mid = client.get("/api/models").json()[0]["id"]
    assert "default_model_id" not in client.get("/api/settings").json()
    client.put("/api/settings", json={"default_model_id": mid})  # ignored, not stored
    assert "default_model_id" not in client.get("/api/settings").json()


def test_api_directory_browser(client, tmp_path):
    (tmp_path / "b_dir").mkdir()
    (tmp_path / "A_dir").mkdir()
    (tmp_path / "file.txt").write_text("x")
    got = client.get("/api/fs/dirs", params={"path": str(tmp_path)}).json()
    assert got["path"] == str(tmp_path) and got["parent"] == str(tmp_path.parent)
    assert [d["name"] for d in got["dirs"]] == ["A_dir", "b_dir"]  # directories only, case-insensitive order
    assert got["dirs"][0]["path"] == str(tmp_path / "A_dir")
    assert client.get("/api/fs/dirs").json()["path"] == os.path.expanduser("~")
    assert client.get("/api/fs/dirs", params={"path": str(tmp_path / "file.txt")}).status_code == 400


def test_api_mode_prompts_are_editable(client):
    s = client.get("/api/settings").json()
    assert set(s["mode_prompts"]) == {"task", "chat", "delegation", "parallel_tools", "vision", "memory"} and "{mode}" in s["system_prompt"]
    client.put("/api/settings", json={"mode_prompts": {"chat": "<mode>custom chat</mode>"}})
    s = client.get("/api/settings").json()
    assert s["mode_prompts"]["chat"] == "<mode>custom chat</mode>"
    assert s["mode_prompts"]["task"] == s["defaults"]["mode_prompts"]["task"]
    client.put("/api/settings", json={"mode_prompts": {"chat": ""}})  # empty restores the default
    assert client.get("/api/settings").json()["mode_prompts"]["chat"] == s["defaults"]["mode_prompts"]["chat"]


def test_api_task_list_shows_mcp_tasks_only(client, tmp_path):
    import time

    tasks = client.app.state.tasks
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "a chat message"})
    client.portal.call(tasks.submit, "an mcp task", str(tmp_path), "caller 1")
    for _ in range(100):
        listing = client.get("/api/tasks").json()
        if listing["items"] and listing["items"][0]["status"] == "succeeded":
            break
        time.sleep(0.05)
    assert [t["instruction"] for t in listing["items"]] == ["an mcp task"] and listing["total"] == 1
    assert client.get("/api/tasks?q=chat").json()["total"] == 0
    assert client.get("/api/sessions?source=chat").json()["total"] == 1


def test_mcp_endpoint_can_be_switched_off(client):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    headers = {"Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8730"}
    assert client.get("/api/meta").json()["mcp_enabled"] is True
    assert client.post("/mcp", json=init, headers=headers).status_code == 200
    client.put("/api/settings", json={"mcp_enabled": False})
    off = client.post("/mcp", json=init, headers=headers)
    assert off.status_code == 503 and "turned off" in off.json()["error"]
    assert client.get("/api/meta").json()["mcp_enabled"] is False  # the panel API is unaffected
    assert client.get("/api/settings").json()["mcp_enabled"] is False
    client.put("/api/settings", json={"mcp_enabled": True})
    assert client.post("/mcp", json=init, headers=headers).status_code == 200



def test_api_command_timeouts_have_a_minimum_of_one(client):
    # ADR 0026/0091: the two command timeouts are never 0 (no upper bound).
    for key in ("command_timeout_s", "command_timeout_max_s"):
        assert client.put("/api/settings", json={key: 0}).status_code == 400
        assert client.put("/api/settings", json={key: -1}).status_code == 400
        assert client.put("/api/settings", json={key: 10**9}).status_code == 200
        assert client.get("/api/settings").json()[key] == 10**9


def test_api_chat_time_limit(client, tmp_path):
    # ADR 0047: chat messages have their own limit, 0 = none and the default;
    # AgentTasks keep theirs (30 minutes, never 0).
    s = client.get("/api/settings").json()
    assert s["chat_timeout_s"] == 0 and s["task_timeout_s"] == 1800
    assert client.put("/api/settings", json={"chat_timeout_s": 600}).status_code == 200
    assert client.get("/api/settings").json()["chat_timeout_s"] == 600
    assert client.put("/api/settings", json={"chat_timeout_s": 0}).status_code == 200
    assert client.put("/api/settings", json={"chat_timeout_s": -1}).status_code == 400
    assert client.put("/api/settings", json={"task_timeout_s": 0}).status_code == 400
    # A session may carry its own limit (no dialog shows it yet): null follows the setting.
    opts = lambda sid: client.get(f"/api/sessions/{sid}").json()["options"]
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    assert opts(sid)["timeout_s"] is None
    assert client.put(f"/api/sessions/{sid}", json={"timeout_s": 900}).status_code == 200
    assert opts(sid)["timeout_s"] == 900
    client.put(f"/api/sessions/{sid}", json={"title": "renamed"})  # left out: kept
    assert opts(sid)["timeout_s"] == 900
    assert client.put(f"/api/sessions/{sid}", json={"timeout_s": 0}).status_code == 200
    assert opts(sid)["timeout_s"] == 0
    assert client.put(f"/api/sessions/{sid}", json={"timeout_s": None}).status_code == 200
    assert opts(sid)["timeout_s"] is None
    assert client.put(f"/api/sessions/{sid}", json={"timeout_s": -5}).status_code == 400
    other = client.post("/api/sessions", json={"cwd": str(tmp_path), "timeout_s": 120}).json()["id"]
    assert opts(other)["timeout_s"] == 120


def test_api_compaction_threshold(client, tmp_path):
    # ADR 0059: a chat default and an integration one replace the single system
    # setting; a conversation may carry its own, null follows the chat default.
    s = client.get("/api/settings").json()
    assert s["compaction_threshold_chat"] == 0.85 and s["integration_compaction_threshold"] == 0.2
    assert "compaction_threshold" not in s
    assert client.put("/api/settings", json={"compaction_threshold_chat": 0.6}).status_code == 200
    assert client.get("/api/settings").json()["compaction_threshold_chat"] == 0.6
    assert client.put("/api/settings", json={"integration_compaction_threshold": 0.95}).status_code == 200
    assert client.put("/api/settings", json={"integration_compaction_threshold": 0.2}).status_code == 200
    for bad in (0.19, 0.96, 1):
        assert client.put("/api/settings", json={"compaction_threshold_chat": bad}).status_code == 400
        assert client.put("/api/settings", json={"integration_compaction_threshold": bad}).status_code == 400
    s = client.get("/api/settings").json()
    assert s["compaction_threshold_chat"] == 0.6 and s["integration_compaction_threshold"] == 0.2

    opts = lambda sid: client.get(f"/api/sessions/{sid}").json()["options"]
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    assert opts(sid)["compaction_threshold"] is None
    assert client.put(f"/api/sessions/{sid}", json={"compaction_threshold": 0.5}).status_code == 200
    assert opts(sid)["compaction_threshold"] == 0.5
    client.put(f"/api/sessions/{sid}", json={"title": "renamed"})  # left out: kept
    assert opts(sid)["compaction_threshold"] == 0.5
    for bad in (0.1, 0.951, 2):
        assert client.put(f"/api/sessions/{sid}", json={"compaction_threshold": bad}).status_code == 400
    assert opts(sid)["compaction_threshold"] == 0.5
    other = client.post("/api/sessions", json={"cwd": str(tmp_path), "compaction_threshold": 0.7}).json()["id"]
    assert opts(other)["compaction_threshold"] == 0.7
    assert client.post("/api/sessions", json={"cwd": str(tmp_path), "compaction_threshold": 0.99}).status_code == 400
    # the list says where each conversation compacts, for its 🧮 marking
    rows = lambda: {r["id"]: r for r in client.get("/api/sessions").json()["items"]}
    assert rows()[sid]["compaction_threshold"] == 0.5 and rows()[other]["compaction_threshold"] == 0.7
    assert "options" not in rows()[sid]
    assert client.put(f"/api/sessions/{sid}", json={"compaction_threshold": None}).status_code == 200
    assert opts(sid)["compaction_threshold"] is None
    assert rows()[sid]["compaction_threshold"] == 0.6  # back on the chat default


def test_api_retry_and_failover_settings(client):
    """The pinned retry count, the automatic retry count and the automatic
    rotation budget are panel settings."""
    s = client.get("/api/settings").json()
    assert s["pinned_model_retries"] == 3 and s["auto_failover_models"] == 5
    assert s["auto_model_retries"] == 1
    assert s["defaults"]["pinned_model_retries"] == 3
    assert s["defaults"]["auto_failover_models"] == 5
    assert s["defaults"]["auto_model_retries"] == 1
    for bad in (-1, 21):
        assert client.put("/api/settings", json={"pinned_model_retries": bad}).status_code == 400
    for bad in (0, 11):
        assert client.put("/api/settings", json={"auto_model_retries": bad}).status_code == 400
    for bad in (0, 100):
        assert client.put("/api/settings", json={"auto_failover_models": bad}).status_code == 400
    assert client.put("/api/settings", json={"pinned_model_retries": 0}).status_code == 200
    assert client.put("/api/settings", json={"pinned_model_retries": 20}).status_code == 200
    assert client.get("/api/settings").json()["pinned_model_retries"] == 20
    assert client.put("/api/settings", json={"auto_model_retries": 1}).status_code == 200
    assert client.put("/api/settings", json={"auto_model_retries": 10}).status_code == 200
    assert client.get("/api/settings").json()["auto_model_retries"] == 10
    assert client.put("/api/settings", json={"auto_failover_models": 1}).status_code == 200
    assert client.put("/api/settings", json={"auto_failover_models": 99}).status_code == 200
    assert client.get("/api/settings").json()["auto_failover_models"] == 99


async def test_task_can_set_its_own_time_limit(db, tmp_path):
    add_model(db, "m")
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 1"}}])
    tm = manager(db, FakeLLM({"m": [slow, sse("done")]}))
    await tm.start()
    assert db.get_setting("task_timeout_s") == 1800  # the default limit is 30 minutes
    short = tm.submit("too slow for 0.5s", str(tmp_path), timeout_s=0.5)
    task = await tm.wait(short, 10)
    assert task["status"] == "over_limit" and "0.5 seconds" in task["error"] and task["timeout_s"] == 0.5
    assert task["result"] == "done"  # the conclusion it wrote when told to stop (ADR 0103)
    async with Client(McpFace(db, tm).server) as client:
        schema = {t.name: t.input_schema for t in (await client.list_tools()).tools}["submit_tasks"]
        item = schema["properties"]["tasks"]["items"]
        assert "timeout_s" not in item["properties"] and item["required"] == ["prompt"]
        assert "cwd" in schema["properties"] and schema["required"] == ["tasks"]
        r = await client.call_tool("submit_tasks", {"tasks": [{"prompt": "x", "cwd": str(tmp_path), "timeout_s": 90}], "cwd": str(tmp_path)})
        receipt = json.loads(next(l for l in r.content[0].text.splitlines() if l.startswith("ids: "))[5:])[0]  # noqa
        assert db.get_task(receipt)["timeout_s"] is None  # a legacy argument is ignored
        r = await client.call_tool("submit_tasks", {"tasks": [{"prompt": "x", "cwd": str(tmp_path), "timeout_s": -1}], "cwd": str(tmp_path)})
        assert not r.is_error
    await tm.stop()


def test_api_create_task_and_search(client, tmp_path):
    import time

    assert client.post("/api/tasks", json={"instruction": " ", "cwd": str(tmp_path)}).status_code == 400
    assert client.post("/api/tasks", json={"instruction": "x", "cwd": str(tmp_path / "nope")}).status_code == 400
    assert client.post("/api/tasks", json={"instruction": "x", "cwd": str(tmp_path), "timeout_s": 0}).status_code == 400
    first = client.post("/api/tasks", json={"instruction": "调研 alpha 模块", "cwd": str(tmp_path), "timeout_s": 120}).json()["id"]
    client.post("/api/tasks", json={"instruction": "检查 beta 日志", "cwd": str(tmp_path)})
    for _ in range(100):
        listing = client.get("/api/tasks").json()
        if listing["counts"].get("succeeded") == 2:
            break
        time.sleep(0.05)
    assert listing["total"] == 2 and listing["counts"] == {"succeeded": 2} and listing["default_timeout_s"] == 1800
    got = client.get(f"/api/tasks/{first}").json()
    assert got["caller"] == "panel" and got["timeout_s"] == 120 and got["mode"] == "task"
    find = lambda q: [t["instruction"] for t in client.get("/api/tasks", params={"q": q}).json()["items"]]
    assert find("alpha") == ["调研 alpha 模块"] and find("调研") == ["调研 alpha 模块"]
    assert find("  beta  ") == ["检查 beta 日志"]            # surrounding spaces do not matter
    assert find("模块 alpha") == ["调研 alpha 模块"]          # words in any order
    assert len(find("hi there")) == 2                          # matches the result text too
    assert find(first) == ["调研 alpha 模块"] and find("nothing-like-this") == []
    assert client.get("/api/sessions?source=chat").json()["total"] == 0  # panel tasks are not chats


def test_api_create_task_one_off_overrides(client, tmp_path):
    """The panel's new-task dialog can pin a model and set the step limit and
    the compaction threshold of one task (spec 0118, ADR 0120): they land on
    the task session; a field left out follows the task defaults."""
    import time

    model_id = client.get("/api/models").json()[0]["id"]
    # validation: an unknown model, an out-of-range threshold and a negative
    # step limit are refused before anything is created
    assert client.post("/api/tasks", json={"instruction": "x", "cwd": str(tmp_path),
                                           "model_id": 99999}).status_code == 400
    assert client.post("/api/tasks", json={"instruction": "x", "cwd": str(tmp_path),
                                           "compaction_threshold": 0.1}).status_code == 400
    assert client.post("/api/tasks", json={"instruction": "x", "cwd": str(tmp_path),
                                           "max_steps": -1}).status_code == 400
    first = client.post("/api/tasks", json={
        "instruction": "带配置的任务", "cwd": str(tmp_path), "model_id": model_id,
        "max_steps": 12, "compaction_threshold": 0.5}).json()["id"]
    plain = client.post("/api/tasks", json={"instruction": "素任务", "cwd": str(tmp_path)}).json()["id"]
    for _ in range(100):
        listing = client.get("/api/tasks").json()
        if listing["counts"].get("succeeded") == 2:
            break
        time.sleep(0.05)
    assert listing["counts"] == {"succeeded": 2}
    rows = {s["title"]: s for s in client.get("/api/sessions").json()["items"]}
    pinned = rows["带配置的任务"]
    assert pinned["compaction_threshold"] == 0.5  # the dialog's own value beats the fixed 85%
    assert rows["素任务"]["compaction_threshold"] == 0.85
    session_id = client.get(f"/api/tasks/{first}").json()["session_id"]
    plain_session = client.get(f"/api/tasks/{plain}").json()["session_id"]
    detail = client.get(f"/api/sessions/{session_id}").json()
    assert detail["model_id"] == model_id and detail["options"]["max_steps"] == 12
    assert not client.get(f"/api/sessions/{plain_session}").json()["model_id"]
    assert client.get(f"/api/sessions/{plain_session}").json()["options"]["max_steps"] is None


def test_last_used_model_dialog_option(client, tmp_path):
    """The new-session dialog offers "last used model" only when a record exists;
    choosing it pins the new conversation to a snapshot of the record (ADR 0027)."""
    import time

    work = tmp_path / "work"
    work.mkdir()
    # No record yet: the dialog has no last-used option to give.
    assert client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()["last_model"] is None
    assert client.post("/api/sessions", json={"cwd": str(work), "last_model": True}).status_code == 400
    assert client.get("/api/sessions").json()["total"] == 0  # the refusal left no session behind

    # A chat turn records the model it started with (the person spoke)…
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"})
    for _ in range(100):
        if client.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "succeeded":
            break
        time.sleep(0.05)
    mid = client.get("/api/models").json()[0]["id"]
    defaults = client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()
    assert defaults["last_model"]["id"] == mid and defaults["last_model"]["label"]

    # Creating with last_model pins the new conversation to that exact model.
    new = client.post("/api/sessions", json={"cwd": str(work), "last_model": True}).json()
    assert new["model_id"] == mid and new["auto_order"] is None

    # Closing the provider removes its model from the choice lists, including
    # "last used" — but leaves the model itself in /models for the settings page.
    client.put("/api/settings", json={"last_chat_model_id": mid})
    db = client.app.state.db
    provider_id = client.get("/api/models").json()[0]["provider_id"]
    db.execute("UPDATE providers SET enabled = 0 WHERE id = ?", (provider_id,))
    assert client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()["last_model"] is None
    assert client.post("/api/sessions", json={"cwd": str(work), "last_model": True}).status_code == 400
    assert any(m["id"] == mid for m in client.get("/api/models").json())


def test_random_model_choice_draws_once_and_pins(client, tmp_path):
    """"Random" for a conversation is a one-shot draw that pins a model (ADR
    0033): at creation, or by `random_model` on an existing session (the TUI's
    /model random). It is not a state a session can be in, and tasks alone may
    follow "random" as an order."""
    work = tmp_path / "work"
    work.mkdir()
    ids = {client.get("/api/models").json()[0]["id"]}
    pid = client.get("/api/models").json()[0]["provider_id"]
    for name in ("n1", "n2"):
        ids.add(client.post("/api/models", json={"provider_id": pid, "model": name, "tier": 7,
                                                 "context_window": 100000}).json()["id"])
    drawn = set()
    for _ in range(40):
        new = client.post("/api/sessions", json={"cwd": str(work), "random_model": True}).json()
        assert new["auto_order"] is None
        drawn.add(new["model_id"])
    assert drawn == ids                                    # every model, whatever its tier
    sid = new["id"]
    # inside a conversation there is no "random" order to choose
    assert client.put(f"/api/sessions/{sid}", json={"auto_order": "random"}).status_code == 400
    # …only the one-shot redraw, which pins again
    assert client.put(f"/api/sessions/{sid}", json={"random_model": True}).json() == {"ok": True}
    assert client.get(f"/api/sessions/{sid}").json()["model_id"] in ids
    for body in ({"random_model": True, "model_id": new["model_id"]}, {"random_model": True, "auto_order": "high"}):
        assert client.put(f"/api/sessions/{sid}", json=body).status_code == 400
        assert client.post("/api/sessions", json={"cwd": str(work), **body}).status_code == 400

    # the system settings: a new chat may open on "random" and the chat order
    # stays what it was; "random" is an order for tasks, not for chat turns
    before = client.get("/api/settings").json()["model_sort_chat"]
    assert client.put("/api/settings", json={"default_chat_choice": "random"}).status_code == 200
    got = client.get("/api/settings").json()
    assert got["default_chat_choice"] == "random" and got["model_sort_chat"] == before
    assert client.put("/api/settings", json={"model_sort_chat": "random"}).status_code == 400
    assert client.put("/api/settings", json={"model_sort_task": "random"}).status_code == 200
    assert client.get("/api/settings").json()["model_sort_task"] == "random"

    # nothing to draw from: an error, and no conversation is made
    for mid in ids:
        full = next(m for m in client.get("/api/models").json() if m["id"] == mid)
        client.put(f"/api/models/{mid}", json=dict(full, enabled=False))
    total = client.get("/api/sessions?source=chat").json()["total"]
    assert client.post("/api/sessions", json={"cwd": str(work), "random_model": True}).status_code == 400
    assert client.put(f"/api/sessions/{sid}", json={"random_model": True}).status_code == 400
    assert client.get("/api/sessions?source=chat").json()["total"] == total


def test_api_new_session_takes_the_dialogs_settings(client, tmp_path):
    """The panel asks for the settings before it creates the conversation: the
    defaults endpoint shows what the service would have used (the chat settings
    alone, ADR 0025), and `POST /sessions` applies the fields the dialog changed."""
    work = tmp_path / "work"
    work.mkdir()
    defaults = client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()
    assert defaults["project_mcp"] is True and defaults["skills"] is True and defaults["schedules"] is True
    # a folder that does not exist is refused here exactly as it is on create
    assert client.get("/api/sessions/defaults", params={"cwd": str(tmp_path / "nope")}).status_code == 400

    # the chat settings' defaults drive it: turning the system-MCP and
    # scheduled-task defaults off is what a new conversation inherits
    client.put("/api/settings", json={"default_session_system_mcp": False, "default_session_schedules": False})
    split = client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()
    assert split["project_mcp"] is True and split["system_mcp"] is False and split["schedules"] is False

    session = client.post("/api/sessions", json={
        "cwd": str(work), "title": "planned", "model_id": 1, "project_mcp": False, "skills": False,
    }).json()
    opts = session["options"]
    assert session["title"] == "planned" and session["model_id"] == 1
    assert opts["project_mcp"] is False and opts["skills"] is False
    # system_mcp was not sent: it keeps the default the chat settings gave it
    assert opts["system_mcp"] is False and opts["schedules"] is False
    # the switches stay on the session alone (ADR 0025): the folder is left alone
    assert client.get("/api/sessions/defaults", params={"cwd": str(work)}).json()["skills"] is True
    plain = client.post("/api/sessions", json={"cwd": str(work)}).json()
    assert plain["title"] == "" and plain["model_id"] is None
    assert plain["options"]["skills"] is True and plain["options"]["project_mcp"] is True
    # the system-MCP and schedule defaults come from the chat settings
    assert plain["options"]["system_mcp"] is False and plain["options"]["schedules"] is False


def test_default_switches_before_and_after_the_split(db):
    """The system-MCP default got its own setting later: an install that never
    saved it keeps following the shared MCP switch, as it always did."""
    tm = manager(db, FakeLLM({}))
    assert tm.new_session_switches("") == {
        "project_mcp": True, "system_mcp": True, "skills": True, "system": True,
        "schedules": True, "tasks": True, "bash_bg": True, "modify_exec": True,
        "project_instructions": True, "system_instructions": True, "vision": False, "image_gen": False, "video_gen": False, "memory": True}
    db.set_setting("default_session_mcp", False)
    assert tm.new_session_switches("")["project_mcp"] is False
    assert tm.new_session_switches("")["system_mcp"] is False  # follows the shared one
    db.set_setting("default_session_system_mcp", True)
    assert tm.new_session_switches("")["system_mcp"] is True  # its own setting wins


def test_api_session_info(client, tmp_path):
    """The info dialog's facts: what the session did and what its next turn gets."""
    import time

    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work), "title": "about"}).json()["id"]
    task_id = client.post(f"/api/sessions/{sid}/messages", json={"text": "look around"}).json()["task_id"]
    for _ in range(100):
        if client.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "succeeded":
            break
        time.sleep(0.05)
    got = client.get(f"/api/sessions/{sid}/info").json()
    assert got["id"] == sid and got["title"] == "about" and got["cwd"] == str(work)
    assert got["source"] == "chat" and got["mode"] == "chat"
    assert got["turns"] == 1 and got["rounds"] == 1
    assert got["models"] == ["fake/m"]
    assert "A person is talking with you" in got["system_prompt"]  # the chat mode section
    assert "read" in got["tools"]
    # the prompt preview (ADR 0033): the definitions of those tools, and an estimate
    assert json.loads(got["tool_definitions"])[0]["function"]["name"] == got["tools"][0]
    assert got["preview_tokens"] > 100
    assert got["created_at"] <= got["updated_at"]
    # a session that does not exist is a 404
    assert client.get("/api/sessions/s_missing/info").status_code == 404


def test_api_model_tier_is_limited_to_99(client):
    """A tier is a number from 1 to 99; PUT /models enforces the range."""
    got = client.get("/api/models").json()[0]
    mid, full = got["id"], {k: got[k] for k in
                           ("provider_id", "model", "label", "tier", "context_window",
                            "max_output_tokens", "concurrency", "effort_param", "effort_value", "enabled")}
    out = dict(full, tier=100)
    assert client.put(f"/api/models/{mid}", json=out).status_code == 400
    client.put(f"/api/models/{mid}", json=dict(full, tier=99))
    assert client.get("/api/models").json()[0]["tier"] == 99


def test_api_queues_a_message_and_takes_it_back(client, tmp_path):
    """A message sent while a turn is going queues behind it (ADR 0013) and can
    be taken back before it starts."""
    import time

    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}])
    client.fake.scripts["m"] = [slow, sse("first"), sse("second")]
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "go"})
    for _ in range(100):
        if client.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "running":
            break
        time.sleep(0.05)
    second = client.post(f"/api/sessions/{sid}/messages", json={"text": "and then this"}).json()["task_id"]
    assert client.get(f"/api/sessions/{sid}").json()["tasks"][1]["status"] == "queued"
    # taking it back removes it as if it had never been sent
    assert client.delete(f"/api/tasks/{second}").status_code == 200
    time.sleep(0.2)
    assert client.get(f"/api/tasks/{second}").status_code == 404


def test_api_compacts_a_session(client, tmp_path):
    """POST /compact queues a compaction turn; an empty history is a 409."""
    import time

    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    assert client.post(f"/api/sessions/{sid}/compact").status_code == 409
    assert client.post("/api/sessions/s_missing/compact").status_code == 404
    client.fake.scripts["m"] = [sse("lorem " * 30000)]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"})
    for _ in range(100):
        if client.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "succeeded":
            break
        time.sleep(0.05)
    client.fake.scripts["m"] = [sse("a short summary")]  # the compact turn writes the summary
    r = client.post(f"/api/sessions/{sid}/compact", json={"instructions": " keep it short "})
    task_id = r.json()["task_id"]
    for _ in range(100):
        tasks = client.get(f"/api/sessions/{sid}").json()["tasks"]
        if tasks[-1]["status"] == "succeeded":
            break
        time.sleep(0.05)
    assert tasks[-1]["id"] == task_id and tasks[-1]["mode"] == "compact"
    assert tasks[-1]["result"] == "a short summary"  # the summary, not the old result


async def test_manual_compaction_replaces_the_history_by_a_summary(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "seq 1 2000"}}],
            usage={"prompt_tokens": 300, "completion_tokens": 10}),
        sse("The number is 42."),
        sse("Still 42."),
    ]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    await tm.wait(tm.send(sid, "What does the command print?"), 5)
    await tm.wait(tm.compact(sid, "keep the number"), 5)
    # the history is now the summary exchange, not the old conversation
    messages = json.loads(db.get_session(sid)["messages"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert "<progress_summary>\nStill 42.\n</progress_summary>" in messages[0]["content"]
    # the summary call saw the whole history; the instruction rides along
    req = fake.requests[-1]
    assert [m["role"] for m in req["messages"]] == ["system", "user"]
    assert "<work_log>" in req["messages"][1]["content"]
    assert "keep the number" in req["messages"][1]["content"]
    await tm.stop()


async def test_manual_compaction_leaves_the_history_alone_when_it_fails(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("hi"), sse("hello again")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    await tm.wait(tm.send(sid, "hello"), 5)
    task = await tm.wait(tm.compact(sid), 5)
    assert task["status"] == "failed" and "would not be smaller" in task["error"]
    # the history is what it was: the summary never landed
    messages = json.loads(db.get_session(sid)["messages"])
    assert [m["content"] for m in messages] == ["hello", "hi"]
    await tm.stop()


class GatedAgent(Agent):
    """An agent whose first turn only ends when the test releases it: lets a
    message pile up behind a running one deterministically."""

    def __init__(self, *args):
        super().__init__(*args)
        self.gate = None
        self.released = False

    async def run(self, task, emit, **kw):
        if self.gate is not None and not self.released:
            await self.gate.wait()
        return await super().run(task, emit, **kw)

    def release(self):
        self.released = True
        if self.gate is not None:
            self.gate.set()


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_manual_compaction_is_a_turn_that_waits_and_can_be_taken_back(db, tmp_path):
    add_model(db, "m")
    agent = GatedAgent(db, Scheduler(db, random.Random(0)), None, FakeLLM({"m": [sse("one"), sse("two")]}).client())
    tm = TaskManager(db, agent)
    agent.gate = asyncio.Event()
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "one")
    await until(lambda: tm.is_waiting(first) is False)
    compaction = tm.compact(sid, "focus")  # queues behind the running turn
    assert tm.is_waiting(compaction)
    compaction2 = tm.compact(sid)  # and a second one behind it
    assert tm.is_waiting(compaction2)
    agent.release()
    await tm.wait(first, 5)
    assert not tm.is_waiting(compaction)  # it starts when the turn ends
    assert tm.withdraw(compaction2) is not None  # taken back before it starts
    assert tm.withdraw(compaction2) is None  # already gone
    with pytest.raises(LookupError):
        tm.compact("s_missing")
    await tm.stop()


def test_parallel_tasks_is_a_variable_of_the_system_prompt(db, tmp_path):
    from mrouteagent.agent import system_prompt
    from mrouteagent.defaults import DEFAULT_SYSTEM_PROMPT

    # The environment block carries the guidance entries ahead of the memory
    # section; the mode sections follow it.
    assert "</rules>\n\n<environment>" in DEFAULT_SYSTEM_PROMPT
    assert DEFAULT_SYSTEM_PROMPT.index("{guidance}") < DEFAULT_SYSTEM_PROMPT.index("{memory}")
    assert DEFAULT_SYSTEM_PROMPT.index("</environment>") < DEFAULT_SYSTEM_PROMPT.index("{mode}")
    assert "{mode}\n\n{parallel_tools}" in DEFAULT_SYSTEM_PROMPT
    # Every tool-bearing turn gets the independent general section; task tools
    # add the separate delegation section.
    with_tools = system_prompt(db, "chat", str(tmp_path),
                               ["read", "mcp__mrouteagent__submit_tasks"])
    assert "<parallel_tools>" in with_tools and "{parallel_tools}" not in with_tools
    assert with_tools.count("<parallel_tasks>") == 1 and "{parallel_tasks}" not in with_tools
    # the memory bullet follows the task memory setting (ADR 0054): on by
    # default, off with the setting, placeholder gone either way
    assert "{parallel_memory}" not in with_tools and "has the same memory tools" in with_tools
    db.set_setting("task_memory", False)
    mem_off = system_prompt(db, "chat", str(tmp_path),
                            ["read", "mcp__mrouteagent__submit_tasks"])
    assert "has the same memory tools" not in mem_off and "{parallel_memory}" not in mem_off
    assert "The parent owns the conclusions and final answer." in mem_off
    # Without task tools delegation goes, but the general section remains.
    without = system_prompt(db, "chat", str(tmp_path), ["read"])
    assert "<parallel_tools>" in without and "{parallel_tools}" not in without
    assert "<parallel_tasks>" not in without and "{parallel_tasks}" not in without
    # A compacting turn does not advertise either section.
    compact = system_prompt(db, "compact", str(tmp_path), ["read"])
    assert "<parallel_tools>" not in compact and "{parallel_tools}" not in compact
    # The background advice — warning included — rides on `{parallel_background}`
    # alone, so an edited copy of the section behaves the same way: it reads as
    # it stands without background tools, and gains the whole part with them.
    db.set_setting("mode_prompt_parallel_tools",
                   "<parallel_tools>\nCustom rules.\n{parallel_background}\n</parallel_tools>")
    edited = system_prompt(db, "chat", str(tmp_path), ["read"])
    assert "<parallel_tools>\nCustom rules.\n</parallel_tools>" in edited
    edited_bg = system_prompt(db, "chat", str(tmp_path), ["read", "bash_background"])
    assert "Custom rules." in edited_bg and "background is not magic" in edited_bg
    assert "start it with `bash_background`" in edited_bg and "{parallel_background}" not in edited_bg
    # a prompt saved before the variable existed is migrated: the section lands
    # where {mode} was, before the environment
    db.set_setting("system_prompt", "OLD {mode} END {tools}")
    old = system_prompt(db, "chat", str(tmp_path), ["read", "mcp__mrouteagent__submit_tasks"])
    assert old.startswith("OLD ") and "</mode>\n\n<parallel_tools>" in old
    assert old.index("</mode>") < old.index("<parallel_tools>") < old.index("END")


async def test_waiting_message_starts_however_the_turn_ends(db, tmp_path):
    """The queued turn starts whatever happens to the running one: success,
    failure or cancellation."""
    add_model(db, "m", tier=1)
    add_model(db, "b", tier=1)
    fake = FakeLLM({"m": [sse("m ok"), sse("m again")], "b": [httpx.Response(500, text="down")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "one")          # succeeds
    second = tm.send(sid, "two")
    assert (await tm.wait(first, 5))["status"] == "succeeded"
    assert (await tm.wait(second, 5))["result"] == "m again"
    # a failing turn: the queued one still runs
    third = tm.send(sid, "three")
    fake.scripts["b"] = [httpx.Response(500, text="down"), httpx.Response(500, text="down"),
                         httpx.Response(500, text="down"), sse("b done")]
    db.execute("UPDATE sessions SET last_model_id = NULL WHERE id = ?", (sid,))
    # force the next turn onto the broken model: pin it
    models = db.list_models()
    broken = next(m for m in models if m["model"] == "b")
    await tm.stop()


async def test_waiting_message_can_be_taken_back(db, tmp_path):
    add_model(db, "m")
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 30"}}])
    tm = manager(db, FakeLLM({"m": [slow, sse("done")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    second = tm.send(sid, "and then this")
    assert tm.withdraw(second) is not None
    assert db.get_task(second) is None
    tm.cancel(first)
    await tm.wait(first, 5)
    await asyncio.sleep(0.3)  # nothing else starts
    assert not tm.running
    await tm.stop()


async def test_waiting_messages_keep_their_order_over_a_restart(db, tmp_path):
    add_model(db, "m")
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 30"}}])
    tm = manager(db, FakeLLM({"m": [slow, sse("first out"), sse("second out"), sse("third out")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    first = tm.send(sid, "one")
    await until(lambda: (tmp_path / "started").exists())
    tm.send(sid, "two")
    tm.send(sid, "three")
    # a restart of the service: the waiting messages survive, and the release
    # point at startup merges them into one turn in send order (ADR 0138)
    await tm.stop()
    tm2 = manager(db, FakeLLM({"m": [sse("second out"), sse("third out")]}))
    await tm2.start()
    rows = db.all("SELECT id, instruction FROM tasks WHERE session_id = ? ORDER BY rowid", (sid,))
    assert len(rows) == 2 and rows[0]["instruction"] == "one"
    assert merged_index(rows[1]["instruction"]) == ["two", "three"]
    assert (await tm2.wait(rows[1]["id"], 5))["result"] == "second out"
    await tm2.stop()


def test_api_task_prompt_preview(client, tmp_path, monkeypatch):
    """ADR 0033, 0035: the prompt every AgentTask would get, with what the
    caller decides left as variables. Nothing depends on the project."""
    import mrouteagent.skills as skills
    monkeypatch.setattr(skills, "system_skills_dir", lambda: tmp_path / "skills")
    (tmp_path / "skills" / "sys-skill").mkdir(parents=True)
    (tmp_path / "skills" / "sys-skill" / "SKILL.md").write_text("---\nname: sys-skill\ndescription: d\n---\nBody.")
    got = client.get("/api/tasks/prompt-preview").json()
    prompt = got["system_prompt"]
    assert "{cwd}" in prompt
    for gone in ("{project_instructions}", "{project_skills}", "{project_mcp_tools}"):
        assert gone not in prompt and gone not in got["tools"] and gone not in got["variables"]
    # out of the box: no skills, no instruction files, built-in tools only
    assert "<skills>" not in prompt and "<system_instructions>" not in prompt and "<project_instructions>" not in prompt
    assert "load_skill" not in got["tools"] and "mcp__" not in got["tools"]
    assert "mcp__mrouteagent__submit_tasks" not in prompt and "{parallel_tasks}" not in prompt  # not top-level
    assert "A person is talking with you" not in prompt  # the task mode, not the chat one
    assert got["user_message"] == "{instruction}"
    assert got["prerequisites"].startswith("<prerequisite_results>")
    assert '<task index="{index}" id="{receipt}">\n{prerequisite_result}\n</task>' in got["prerequisites"]
    # the tool definitions: real schemas, valid JSON, no task tools
    assert '"name": "read"' in got["tools"] and "submit_tasks" not in got["tools"]
    assert isinstance(json.loads(got["tools"]), list)
    # where they come from: built-in only, both system groups off
    groups = got["tool_groups"]
    assert groups["builtin"] == len(json.loads(got["tools"])) > 0
    assert (groups["system_mcp"], groups["system_mcp_on"], groups["system_skills"], groups["system_skills_on"]) \
        == (0, False, 0, False)
    # the session id of the memory section is only known when a task is created, too (ADR 0054)
    assert set(got["variables"]) == {"{cwd}", "{session_id}", "{instruction}", "{index}", "{receipt}",
                                     "{prerequisite_result}"}
    assert "Session ID: {session_id}" in prompt
    from mrouteagent import scratch
    assert f"Scratchpad directory: {scratch.path(str(tmp_path / 'data.db'))}" in prompt  # fixed, so no variable (ADR 0045)
    assert got["tokens"] > 100
    # it follows the task settings of right now
    client.put("/api/settings", json={"task_modify_exec": False, "task_system_skills": True})
    again = client.get("/api/tasks/prompt-preview").json()
    assert '"name": "bash"' not in again["tools"]
    assert "- sys-skill: d" in again["system_prompt"] and '"sys-skill"' in again["tools"]
    assert again["tool_groups"]["system_skills"] == 1 and again["tool_groups"]["system_skills_on"] is True
    assert again["tool_groups"]["builtin"] == len(json.loads(again["tools"])) - 1  # load_skill is not built-in
    assert client.get("/api/settings").json()["task_system_skills"] is True
    assert client.get("/api/settings").json()["task_system_mcp"] is False


# -- cutting in (ADR 0036) -----------------------------------------------------
SLOW = {"name": "bash", "arguments": {"command": "touch started; sleep 30"}}


def turn_order(db, sid):
    return [t["instruction"] for t in db.all("SELECT instruction FROM tasks WHERE session_id = ? ORDER BY created_at", (sid,))]


def merged_index(instruction):
    """The original message texts inside a <queued-messages> block, in index order (ADR 0138)."""
    return re.findall(r'<queued-message index="\d+" caller="[^"]*" time="[^"]*">\n(.*?)\n</queued-message>',
                      instruction, re.S)


async def test_waiting_message_cuts_in_and_the_others_stay_in_line(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("second out"), sse("third out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    one, two, three = (tm.send(sid, text) for text in ("one", "two", "three"))
    assert tm.interrupt(two)["status"] == "queued"
    # the turn in progress is stopped the way "stop" stops it
    assert (await tm.wait(running, 5))["status"] == "cancelled"
    # the release point folds the message that cut in (now at the head) and the
    # ones it passed into one merged block, in that order (ADR 0138)
    done = await tm.wait(two, 5)
    assert done["result"] == "first out"
    assert merged_index(done["instruction"]) == ["two", "one", "three"]
    assert db.get_task(one) is None and db.get_task(three) is None  # merged away
    assert turn_order(db, sid) == ["go", done["instruction"]]
    # the turn that cut in saw what the interrupted one had done
    history = fake.requests[1]["messages"]
    assert [m["role"] for m in history] == ["system", "user", "assistant", "tool", "user"]
    assert history[3]["content"] == INTERRUPTED and history[4]["content"] == done["instruction"]
    assert tm.interrupt(two)["status"] == "succeeded"  # long started: nothing happens
    assert tm.interrupt("rcpt_unknown") is None
    await tm.stop()


async def test_the_message_that_cut_in_last_goes_first(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("a"), sse("b"), sse("c")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    one, two, three = (tm.send(sid, text) for text in ("one", "two", "three"))
    tm.interrupt(three)
    tm.interrupt(two)  # while the first turn is still being stopped
    assert (await tm.wait(running, 5))["status"] == "cancelled"
    done = await tm.wait(two, 5)
    assert done["status"] == "succeeded"
    # the last one to cut in leads the merged block, then the one before it,
    # then the message none of them passed (ADR 0138)
    assert merged_index(done["instruction"]) == ["two", "three", "one"]
    assert db.get_task(one) is None and db.get_task(three) is None
    assert turn_order(db, sid) == ["go", done["instruction"]]
    await tm.stop()


async def test_message_sent_to_cut_in_passes_the_waiting_ones(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("now"), sse("later")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    idle = tm.send(sid, "go", interrupt=True)  # nothing to interrupt: an ordinary send
    await until(lambda: (tmp_path / "started").exists())
    waiting = tm.send(sid, "typed in the panel")
    urgent = tm.send(sid, "typed in the terminal", interrupt=True)
    assert (await tm.wait(idle, 5))["status"] == "cancelled"
    done = await tm.wait(urgent, 5)
    assert done["result"] == "now"
    assert merged_index(done["instruction"]) == ["typed in the terminal", "typed in the panel"]
    assert db.get_task(waiting) is None  # merged into the urgent turn
    await tm.stop()


async def test_compaction_in_progress_is_not_interrupted(db, tmp_path):
    add_model(db, "m")
    agent = GatedAgent(db, Scheduler(db, random.Random(0)), None,
                       FakeLLM({"m": [sse("one"), sse("summary"), sse("x out"), sse("y out")]}).client())
    tm = TaskManager(db, agent)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    await tm.wait(tm.send(sid, "one"), 5)
    agent.gate = asyncio.Event()  # the compaction stays in progress until released
    compaction = tm.compact(sid)
    await until(lambda: tm.get(compaction)["status"] == "running")
    x = tm.send(sid, "x")
    with pytest.raises(TurnNotInterruptible):
        tm.interrupt(x)
    y = tm.send(sid, "y", interrupt=True)  # sent to cut in: it waits instead
    assert tm.is_waiting(y) and tm.get(compaction)["status"] == "running"
    second = tm.compact(sid)
    with pytest.raises(TurnNotInterruptible):
        tm.interrupt(second)  # a compaction does not cut in either
    tm.withdraw(second)
    agent.release()
    await tm.wait(compaction, 5)
    assert tm.get(compaction)["status"] != "cancelled"
    # the compaction runs alone; the messages that waited behind it are folded
    # into one merged turn afterwards (ADR 0138)
    done = await tm.wait(x, 5)
    assert done["result"] == "x out"
    assert merged_index(done["instruction"]) == ["x", "y"]
    assert db.get_task(y) is None
    await tm.stop()


async def test_cutting_in_on_a_turn_that_has_not_started_takes_its_place(db, tmp_path):
    """With every runner busy the session's next turn waits in the queue. A
    message that cuts in takes that place; there is nothing to stop."""
    add_model(db, "m")
    db.set_setting("max_concurrency", 1)
    tm = manager(db, FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("b out"), sse("a out")]}))
    await tm.start()
    blocker = tm.submit("occupies the only runner", str(tmp_path))
    await until(lambda: (tmp_path / "started").exists())
    sid = tm.create_session(str(tmp_path))
    a = tm.send(sid, "a")
    b = tm.send(sid, "b")
    assert a in tm.queue and tm.is_waiting(b)
    tm.interrupt(b)
    assert b in tm.queue and tm.is_waiting(a)
    assert tm.get(a)["status"] == "queued"  # not cancelled: it had not started
    tm.cancel(blocker)
    assert (await tm.wait(b, 5))["result"] == "b out"
    assert (await tm.wait(a, 5))["result"] == "a out"
    await tm.stop()


def test_api_lets_a_waiting_message_cut_in(client, tmp_path):
    import time

    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}])
    client.fake.scripts["m"] = [slow, sse("cut in"), sse("in line out"), sse("idle")]
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]

    def tasks():
        return client.get(f"/api/sessions/{sid}").json()["tasks"]

    def wait_for(cond):
        for _ in range(200):
            if cond():
                return
            time.sleep(0.05)
        raise AssertionError("condition not reached")

    first = client.post(f"/api/sessions/{sid}/messages", json={"text": "go"}).json()["task_id"]
    wait_for(lambda: tasks()[0]["status"] == "running")
    in_line = client.post(f"/api/sessions/{sid}/messages", json={"text": "in line"}).json()
    urgent = client.post(f"/api/sessions/{sid}/messages", json={"text": "urgent"}).json()
    assert in_line["waiting"] and urgent["waiting"]
    assert client.post(f"/api/tasks/{urgent['task_id']}/interrupt").json() == {"ok": True}
    wait_for(lambda: client.get(f"/api/tasks/{urgent['task_id']}").json()["status"] == "succeeded")
    assert client.get(f"/api/tasks/{first}").json()["status"] == "cancelled"
    got = tasks()
    assert [t["instruction"] for t in got] == ["go", got[1]["instruction"]]
    assert merged_index(got[1]["instruction"]) == ["urgent", "in line"]
    assert client.get(f"/api/tasks/{in_line['task_id']}").status_code == 404  # merged away
    assert client.post("/api/tasks/rcpt_unknown/interrupt").status_code == 404
    wait_for(lambda: all(t["status"] in ("succeeded", "cancelled") for t in tasks()))
    assert client.get(f"/api/tasks/{urgent['task_id']}").json()["result"] == "cut in"
    # the terminal's way of sending: with nothing in progress it is an ordinary send
    sent = client.post(f"/api/sessions/{sid}/messages", json={"text": "more", "interrupt": True}).json()
    assert sent["waiting"] is False
