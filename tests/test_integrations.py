"""Integrations (ADR 0057): an outside program hands in the messages of its
conversations with a token ticked for it, and reads the replies back from a
numbered event stream; the sessions only show, read-only, on their own page."""

import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import integrations
from mrouteagent.app import State, create_app

FINAL = ("succeeded", "failed", "over_limit", "cancelled")


@contextmanager
def live_server(state):
    """A real HTTP server for testing the endless SSE stream. The in-process
    TestClient collects the whole body before returning, so an endless stream
    hangs before the first line; a real socket lets the reader break out."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "the test server did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    model_id = add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hello from mrouteagent")]})
    state.agent.http = fake.client()
    panel = {"Authorization": f"Bearer {state.db.new_default_token}"}
    external = state.db.create_token("messenger")["token"]
    with TestClient(create_app(state), headers=panel) as c:
        c.state = state
        c.fake = fake
        c.model_id = model_id
        c.ext = {"Authorization": f"Bearer {external}"}
        yield c


def switch_on(client, tmp_path, **more):
    """API 接入现算：给外部令牌勾上 api（ADR 0145）。"""
    body = {"api": True, **more}
    ext = next(t for t in client.state.db.list_tokens() if t["name"] == "messenger")
    assert client.put(f"/api/tokens/{ext['id']}", json=body).status_code == 200
    settings = {k: v for k, v in more.items() if k.startswith("integration_")}
    if settings:
        assert client.put("/api/settings", json=settings).status_code == 200


def message(client, text="hi", conversation="group-cidAB+/c==", kind="group", message_id="m1",
            sender=("10001", "张三"), name="项目群", extra=None, **more):
    body = {"source": "dingtalk", "source_name": "钉钉", "conversation": conversation,
            "conversation_name": name, "kind": kind, "sender": {"id": sender[0], "name": sender[1]},
            "message_id": message_id, "text": text,
            "extra": extra if extra is not None else {"reply_token": "rt-" + message_id}, **more}
    return client.post("/api/integrations/messages", json=body, headers=client.ext)


def wait_task(client, task_id, timeout=10.0):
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


def events(client, after=0):
    return client.state.integrations.events_after("dingtalk", after)


def test_off_by_default_and_the_token_must_be_ticked(client, tmp_path):
    assert client.get("/api/meta").json()["api_enabled"] is False
    assert message(client).status_code == 404
    assert client.get("/api/integrations/status").status_code == 404
    switch_on(client, tmp_path)
    assert client.get("/api/meta").json()["api_enabled"] is True
    # the panel's own token is valid but not ticked for API access
    assert client.post("/api/integrations/messages", json={}).status_code == 403
    assert client.get("/api/integrations/status", params={"source": "dingtalk", "conversation": "x"},
                      headers={"Authorization": "Bearer nope"}).status_code == 401
    tokens = client.get("/api/tokens").json()
    default = next(t for t in tokens if t["name"] == "default")
    assert default["api"] is False and next(t for t in tokens if t["name"] == "messenger")["api"]
    assert client.put(f"/api/tokens/{default['id']}", json={"api": True}).status_code == 200
    assert client.post("/api/integrations/messages", json={"source": "BAD"}).status_code == 400
    # a token created ticked from the panel
    made = client.post("/api/tokens", json={"name": "other", "api": True}).json()
    assert made["api"] is True


def test_a_message_opens_a_session_in_its_own_directory_and_the_reply_comes_back(client, tmp_path):
    switch_on(client, tmp_path)
    out = message(client, "帮我看一下", extra={"reply_token": "rt1", "conversation_id": "cidAB"}).json()
    assert out["duplicate"] is False
    task = wait_task(client, out["task_id"])
    assert task["status"] == "succeeded" and task["result"] == "hello from mrouteagent"
    assert task["instruction"] == "[钉钉·项目群] 张三：\n帮我看一下"
    session = client.get(f"/api/sessions/{out['session_id']}").json()
    # the root is fixed: <data dir>/integrations (ADR 0058)
    assert session["cwd"] == str(tmp_path / "integrations" / "dingtalk" / "group-cidAB__c__")
    assert (tmp_path / "integrations" / "dingtalk" / "group-cidAB__c__").is_dir()
    assert session["ext_source"] == "dingtalk" and session["title"] == "项目群"
    # not in the chat list, only on the integration page
    assert out["session_id"] not in [s["id"] for s in client.get("/api/sessions", params={"source": "chat"}).json()["items"]]
    listed = client.get("/api/integrations/sessions").json()["items"]
    assert [(r["id"], r["name"], r["last_sender"], r["current"], r["status"]) for r in listed] == [
        (out["session_id"], "项目群", "张三", True, "succeeded")]
    wait_for(lambda: [e["type"] for e in events(client)] == ["turn_started", "turn_finished"])
    started, finished = events(client)
    assert finished["data"] == {"mode": "chat", "trigger": "message", "message_id": "m1",
                                "extra": {"reply_token": "rt1", "conversation_id": "cidAB"},
                                "status": "succeeded", "result": "hello from mrouteagent", "error": None}
    assert finished["conversation"] == "group-cidAB+/c==" and finished["session_id"] == out["session_id"]
    assert started["id"] < finished["id"]
    # the same message again: nothing new is queued
    again = message(client, "帮我看一下").json()
    assert again["duplicate"] is True and again["task_id"] == out["task_id"]
    assert len(client.get(f"/api/sessions/{out['session_id']}").json()["tasks"]) == 1


def test_a_direct_conversation_works_under_the_senders_id(client, tmp_path):
    switch_on(client, tmp_path)
    out = message(client, "hi", conversation="dm-10001", kind="direct", name="张三").json()
    task = wait_task(client, out["task_id"])
    assert task["instruction"].startswith("[钉钉·单聊] 张三：\n")
    assert client.get(f"/api/sessions/{out['session_id']}").json()["cwd"] == \
        str(tmp_path / "integrations" / "dingtalk" / "10001" / "dm-10001")  # the id, not the name


def test_new_starts_another_session_in_the_same_directory(client, tmp_path):
    switch_on(client, tmp_path)
    first = message(client, "one", message_id="a").json()
    wait_task(client, first["task_id"])
    body = {"source": "dingtalk", "conversation": "group-cidAB+/c=="}
    assert client.post("/api/integrations/new", json=body, headers=client.ext).json() == {
        "ok": True, "previous_session_id": first["session_id"]}
    status = client.get("/api/integrations/status", params=body, headers=client.ext).json()
    assert status["session_id"] is None and status["turns"] == 0
    second = message(client, "two", message_id="b").json()
    wait_task(client, second["task_id"])
    assert second["session_id"] != first["session_id"]
    cwd = lambda sid: client.get(f"/api/sessions/{sid}").json()["cwd"]
    assert cwd(first["session_id"]) == cwd(second["session_id"])
    listed = client.get("/api/integrations/sessions").json()["items"]
    assert [(r["id"], r["current"]) for r in listed] == [(second["session_id"], True), (first["session_id"], False)]
    status = client.get("/api/integrations/status", params=body, headers=client.ext).json()
    assert status["session_id"] == second["session_id"] and status["turns"] == 1
    assert status["last"]["status"] == "succeeded" and status["running"] is None


def test_stop_cancels_the_running_turn_and_the_waiting_ones(client, tmp_path):
    switch_on(client, tmp_path)
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}])
    client.fake.scripts["m"] = [slow, sse("never")]
    running = message(client, "slow", message_id="a").json()
    wait_for(lambda: client.get(f"/api/tasks/{running['task_id']}").json()["status"] == "running")
    waiting = message(client, "next", message_id="b").json()
    assert waiting["waiting"] is True
    body = {"source": "dingtalk", "conversation": "group-cidAB+/c=="}
    status = client.get("/api/integrations/status", params=body, headers=client.ext).json()
    assert status["running"]["task_id"] == running["task_id"] and status["queued"] == 1
    assert client.post("/api/integrations/stop", json=body, headers=client.ext).json() == {"cancelled": 2}
    assert wait_task(client, running["task_id"])["status"] == "cancelled"
    assert wait_task(client, waiting["task_id"])["status"] == "cancelled"
    wait_for(lambda: len([e for e in events(client) if e["type"] == "turn_finished"]) == 2)
    finished = {e["task_id"]: e["data"] for e in events(client) if e["type"] == "turn_finished"}
    assert finished[waiting["task_id"]]["status"] == "cancelled"
    assert finished[waiting["task_id"]]["extra"] == {"reply_token": "rt-b"}


def test_compact_is_a_turn_and_needs_history(client, tmp_path):
    switch_on(client, tmp_path)
    body = {"source": "dingtalk", "conversation": "group-cidAB+/c=="}
    assert client.post("/api/integrations/compact", json=body, headers=client.ext).status_code == 409
    client.fake.scripts["m"] = [sse("lorem " * 30000)]  # enough history to be worth a summary
    first = message(client, "one", message_id="a").json()
    wait_task(client, first["task_id"])
    client.fake.scripts["m"] = [sse("the summary")]
    out = client.post("/api/integrations/compact", json={**body, "message_id": "c1", "extra": {"reply_token": "rt-c"}},
                      headers=client.ext).json()
    done = wait_task(client, out["task_id"])
    assert done["status"] == "succeeded", done["error"]
    wait_for(lambda: any(e["data"]["mode"] == "compact" and e["type"] == "turn_finished" for e in events(client)))
    done = [e for e in events(client) if e["type"] == "turn_finished"][-1]["data"]
    assert (done["mode"], done["trigger"], done["message_id"], done["extra"]) == (
        "compact", "message", "c1", {"reply_token": "rt-c"})


# ADR 0095: the panel's own detail-dialog writes, with an ordinary panel token
def panel_stop(client, session_id):
    return client.post(f"/api/integrations/sessions/{session_id}/stop")


def panel_cancel_queued(client, session_id):
    return client.post(f"/api/integrations/sessions/{session_id}/cancel-queued")


def notices(client):
    return [e for e in events(client) if e["type"] == "notice"]


def test_panel_stop_cancels_only_the_running_turn_and_notices_the_token_name(client, tmp_path):
    assert panel_stop(client, "s_nope").status_code == 404
    switch_on(client, tmp_path)
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]
    running = message(client, "slow", message_id="a", extra={"reply_token": "rt-stop"}).json()
    wait_for(lambda: client.get(f"/api/tasks/{running['task_id']}").json()["status"] == "running")
    waiting = message(client, "next", message_id="b").json()
    assert waiting["waiting"] is True
    # the default panel token is an administrator, but not ticked for the external API
    assert panel_stop(client, running["session_id"]).json() == {"cancelled": 1}
    assert wait_task(client, running["task_id"])["status"] == "cancelled"
    assert wait_task(client, waiting["task_id"])["status"] == "succeeded"
    wait_for(lambda: any(e["task_id"] == running["task_id"] and e["type"] == "turn_finished" for e in events(client)))
    finished = next(e for e in events(client) if e["task_id"] == running["task_id"] and e["type"] == "turn_finished")
    assert finished["data"]["status"] == "cancelled"
    assert finished["data"]["extra"] == {"reply_token": "rt-stop"}
    assert len(notices(client)) == 1
    notice = notices(client)[0]
    assert notice["data"] == {"text": "default 在面板停止了本会话当前回复",
                              "extra": {"reply_token": "rt-b"}, "trigger": "panel"}
    assert notice["conversation"] == "group-cidAB+/c==" and notice["session_id"] == running["session_id"]


def test_panel_cancel_queued_cancels_all_queued_turns_and_notices_the_token_name(client, tmp_path):
    switch_on(client, tmp_path)
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]),
                                 sse("never"), sse("never")]
    running = message(client, "slow", message_id="a").json()
    wait_for(lambda: client.get(f"/api/tasks/{running['task_id']}").json()["status"] == "running")
    queued = [message(client, t, message_id=m).json() for t, m in (("two", "b"), ("three", "c"))]
    assert all(q["waiting"] for q in queued)
    out = panel_cancel_queued(client, running["session_id"]).json()
    assert out == {"cancelled": 2}
    for q in queued:
        assert wait_task(client, q["task_id"])["status"] == "cancelled"
    wait_for(lambda: len([e for e in events(client) if e["type"] == "turn_finished"
                          and e["data"]["status"] == "cancelled"]) == 2)
    finished = {e["task_id"]: e["data"]["status"] for e in events(client) if e["type"] == "turn_finished"}
    assert all(finished[q["task_id"]] == "cancelled" for q in queued)
    assert len(notices(client)) == 1
    assert notices(client)[0]["data"] == {"text": "default 在面板取消了 2 条排队消息",
                                          "extra": {"reply_token": "rt-c"}, "trigger": "panel"}
    # the running turn keeps going: only waiting messages were cancelled
    assert client.get(f"/api/tasks/{running['task_id']}").json()["status"] == "running"
    panel_stop(client, running["session_id"])
    assert wait_task(client, running["task_id"])["status"] == "cancelled"
    assert len(notices(client)) == 2
    assert notices(client)[1]["data"]["text"] == "default 在面板停止了本会话当前回复"


def test_panel_actions_with_nothing_to_cancel_keep_quiet_and_work_on_old_sessions(client, tmp_path):
    switch_on(client, tmp_path)
    first = message(client, "one", message_id="a").json()
    wait_task(client, first["task_id"])
    # 取消令牌 api 勾选后 API 接入关着：面板的接入会话管理也全部 404（spec 0142 §2）
    ext = next(t for t in client.state.db.list_tokens() if t["name"] == "messenger")
    assert client.put(f"/api/tokens/{ext['id']}", json={"api": False}).status_code == 200
    assert panel_stop(client, first["session_id"]).status_code == 404
    assert panel_cancel_queued(client, first["session_id"]).status_code == 404
    assert client.get("/api/integrations/prompt-preview").status_code == 404
    assert client.get("/api/integrations/sessions").status_code == 404
    switch_on(client, tmp_path)
    assert panel_stop(client, first["session_id"]).json() == {"cancelled": 0}
    assert panel_cancel_queued(client, first["session_id"]).json() == {"cancelled": 0}
    assert notices(client) == []
    # /new leaves this session non-current, but its queued messages are still cancellable
    body = {"source": "dingtalk", "conversation": "group-cidAB+/c=="}
    assert client.post("/api/integrations/new", json=body, headers=client.ext).status_code == 200
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]
    slow = message(client, "slow", message_id="b").json()
    wait_for(lambda: client.get(f"/api/tasks/{slow['task_id']}").json()["status"] == "running")
    # 旧会话不能再从接入收消息；直接送两轮进去，前一轮跑着、后一轮才会排队
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]
    old_running = client.portal.call(client.state.tasks.send, first["session_id"], "old running", "integration:dingtalk")
    wait_for(lambda: client.get(f"/api/tasks/{old_running}").json()["status"] == "running")
    receipt = client.portal.call(client.state.tasks.send, first["session_id"], "old queued", "integration:dingtalk")
    assert client.get(f"/api/tasks/{receipt}").json()["status"] == "queued"
    assert panel_cancel_queued(client, first["session_id"]).json() == {"cancelled": 1}
    assert wait_task(client, receipt)["status"] == "cancelled"
    assert len(notices(client)) == 1
    assert notices(client)[0]["data"] == {"text": "default 在面板取消了 1 条排队消息",
                                          "extra": {"reply_token": "rt-b"}, "trigger": "panel"}
    client.portal.call(client.state.tasks.cancel, old_running)


def test_the_panel_only_looks_and_a_deleted_session_is_replaced(client, tmp_path):
    switch_on(client, tmp_path)
    first = message(client, "one", message_id="a").json()
    wait_task(client, first["task_id"])
    sid = first["session_id"]
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "from the panel"}).status_code == 409
    assert client.post(f"/api/sessions/{sid}/compact", json={}).status_code == 409
    assert client.put(f"/api/sessions/{sid}", json={"title": "x"}).status_code == 409
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert client.get("/api/integrations/sessions").json()["items"] == []
    # the recycle bin tells it apart from a chat (ADR 0058)
    binned = client.get("/api/trash").json()["items"][0]
    assert (binned["id"], binned["ext_source"], binned["ext_source_name"]) == (sid, "dingtalk", "钉钉")
    second = message(client, "two", message_id="b").json()
    assert second["session_id"] != sid
    assert client.post(f"/api/sessions/{sid}/restore").status_code == 200
    listed = client.get("/api/integrations/sessions").json()["items"]
    assert {r["id"]: r["current"] for r in listed} == {sid: False, second["session_id"]: True}


def test_the_integration_settings_apply_to_every_integration_session_at_once(client, tmp_path):
    switch_on(client, tmp_path)
    out = message(client, "one").json()
    wait_task(client, out["task_id"])
    session = lambda: client.state.db.get_session(out["session_id"])
    options = json.loads(session()["options"])
    assert options["vision"] is False and options["max_steps"] == 60 and options["timeout_s"] == 0
    assert options["compaction_threshold"] == 0.2  # 20% by default
    assert session()["auto_order"] == "high" and session()["model_id"] is None
    # nothing of a project: those switches are off and the directory was never scanned (ADR 0058)
    assert (options["project_mcp"], options["skills"], options["project_instructions"]) == (False, False, False)
    assert options["_project_mcp"] == {} and all(s["system"] for s in options["_skills"])
    updated_at = session()["updated_at"]
    assert client.put("/api/settings", json={
        "integration_switches": {"modify_exec": False, "memory": False}, "integration_max_steps": 7,
        "integration_timeout_s": 300, "integration_model_id": client.model_id,
        "integration_compaction_threshold": 0.5}).status_code == 200
    options = json.loads(session()["options"])
    assert options["modify_exec"] is False and options["memory"] is False and options["system"] is True
    assert options["skills"] is False and options["project_mcp"] is False
    assert options["max_steps"] == 7 and options["timeout_s"] == 300 and "_skills" in options
    assert options["compaction_threshold"] == 0.5
    # the chat default does not reach it
    assert client.put("/api/settings", json={"compaction_threshold_chat": 0.3}).status_code == 200
    assert json.loads(session()["options"])["compaction_threshold"] == 0.5
    # nor can the panel give it one of its own
    assert client.put(f"/api/sessions/{out['session_id']}", json={"compaction_threshold": 0.4}).status_code == 409
    assert session()["model_id"] == client.model_id and session()["auto_order"] is None
    assert session()["updated_at"] == updated_at  # not moved up any list
    assert client.put("/api/settings", json={"integration_model_id": 0, "integration_model_sort": "speed"}).status_code == 200
    assert session()["model_id"] is None and session()["auto_order"] == "speed"
    for key in ("vision", "skills", "project_mcp", "project_instructions"):  # not integration switches
        assert client.put("/api/settings", json={"integration_switches": {key: True}}).status_code == 400
    assert list(client.get("/api/settings").json()["integration_switches"]) == list(integrations.SWITCH_KEYS)
    # random draws afresh every turn of an integration session (ADR 0033)
    assert client.put("/api/settings", json={"integration_model_sort": "random"}).status_code == 200
    assert session()["model_id"] is None and session()["auto_order"] == "random"
    assert client.put("/api/settings", json={"integration_model_sort": "fastest"}).status_code == 400
    assert client.get("/api/settings").json()["integration_switches"]["memory"] is False


def test_a_scheduled_turn_reports_with_the_latest_extra(client, tmp_path):
    switch_on(client, tmp_path)
    out = message(client, "one", extra={"reply_token": "first", "conversation_id": "cidAB"}).json()
    wait_task(client, out["task_id"])
    later = message(client, "two", message_id="m2", extra={"reply_token": "second", "conversation_id": "cidAB"}).json()
    wait_task(client, later["task_id"])
    receipt = client.portal.call(client.state.tasks.send, out["session_id"], "[定时任务 sch_1]\n提醒", "schedule")
    assert wait_task(client, receipt)["status"] == "succeeded"
    wait_for(lambda: any(e["task_id"] == receipt and e["type"] == "turn_finished" for e in events(client)))
    done = next(e for e in events(client) if e["task_id"] == receipt and e["type"] == "turn_finished")["data"]
    assert (done["trigger"], done["message_id"], done["extra"]) == (
        "schedule", "", {"reply_token": "second", "conversation_id": "cidAB"})


def test_progress_is_reported_while_a_turn_works(client, tmp_path, monkeypatch):
    monkeypatch.setattr(integrations, "PROGRESS_EVERY_S", 0.0)
    switch_on(client, tmp_path)
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo hi"}}]), sse("done")]
    out = message(client, "work").json()
    wait_task(client, out["task_id"])
    wait_for(lambda: any(e["type"] == "turn_finished" for e in events(client)))
    progress = [e["data"] for e in events(client) if e["type"] == "progress"]
    assert progress and progress[-1]["tool_calls"] == 1 and progress[-1]["rounds"] >= 1
    assert progress[-1]["extra"] == {"reply_token": "rt-m1"} and "elapsed_s" in progress[-1]


def test_the_event_stream_replays_after_the_last_id(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hello from mrouteagent")]})
    state.agent.http = fake.client()
    external = state.db.create_token("messenger")["token"]
    with live_server(state) as base, \
            httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
        client.state = state
        client.ext = {"Authorization": f"Bearer {external}"}
        client.headers["Authorization"] = f"Bearer {state.db.new_default_token}"
        switch_on(client, tmp_path)
        out = message(client, "one").json()
        wait_task(client, out["task_id"])
        wait_for(lambda: len(events(client)) == 2)
        first, second = events(client)

        def read(params, headers=None, want=1):
            got = []
            with client.stream("GET", "/api/integrations/events", params=params,
                               headers={**client.ext, **(headers or {})}) as r:
                assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
                block = {}
                for line in r.iter_lines():
                    if line.startswith("id: "):
                        block["id"] = int(line[4:])
                    elif line.startswith("event: "):
                        block["event"] = line[7:]
                    elif line.startswith("data: "):
                        block["data"] = json.loads(line[6:])
                        got.append(block)
                        block = {}
                        if len(got) == want:
                            break
            return got

        got = read({"source": "dingtalk"}, want=3)
        assert got[0] == {"event": "ready", "data": {"type": "ready", "after": 0}}
        got = got[1:]
        assert [(g["id"], g["event"]) for g in got] == [(first["id"], "turn_started"), (second["id"], "turn_finished")]
        assert got[1]["data"]["data"]["result"] == "hello from mrouteagent"
        got = read({"source": "dingtalk", "after": first["id"]}, want=2)
        assert got[0]["data"]["after"] == first["id"] and got[1]["id"] == second["id"]
        got = read({"source": "dingtalk"}, headers={"Last-Event-ID": str(first["id"])}, want=2)
        assert got[1]["id"] == second["id"]
        # from now on: nothing is replayed, and the stream says where it starts
        got = read({"source": "dingtalk", "after": -1})
        assert got == [{"event": "ready", "data": {"type": "ready", "after": second["id"]}}]
        assert client.get("/api/integrations/events", params={"source": "dingtalk"}).status_code == 403


def test_directory_names_are_made_safe():
    assert integrations.segment("cidAbCd+Ef12/gH3==") == "cidAbCd_Ef12_gH3__"
    assert integrations.segment("张三") == "张三"
    assert integrations.segment("../..") == "_"
    assert integrations.segment("a" * 100) == "a" * 80


def test_the_prompt_preview_follows_the_integration_settings(client, tmp_path):
    switch_on(client, tmp_path)
    p = client.get("/api/integrations/prompt-preview").json()
    assert "{cwd}" in p["system_prompt"] and p["cwd"] == str(tmp_path / "integrations")
    assert p["user_message"] == "[{source_name}·{conversation_name}] {sender}：\n{text}"
    assert {"{cwd}", "{text}", "{sender}"} <= set(p["variables"]) and p["tokens"] > 0
    names = [tool["function"]["name"] if "function" in tool else tool["name"] for tool in json.loads(p["tools"])]
    assert "bash" in names and "schedule_create" in names
    client.put("/api/settings", json={"integration_switches": {"modify_exec": False, "schedules": False}})
    p = client.get("/api/integrations/prompt-preview").json()
    names = [tool["function"]["name"] if "function" in tool else tool["name"] for tool in json.loads(p["tools"])]
    assert "bash" not in names and "schedule_create" not in names


def test_an_integration_turn_that_ran_out_of_time_is_a_delivery(client, tmp_path):
    """An integration session's own limit (ADR 0058) is the task limit: a turn
    it cut off records its wait in the delivery flow too (ADR 0099)."""
    switch_on(client, tmp_path, integration_timeout_s=1)
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 1.5"}}]),
                                sse("wrapped up")]
    out = message(client, "slow", message_id="a").json()
    task = wait_task(client, out["task_id"])
    assert task["status"] == "over_limit" and task["result"] == "wrapped up"
    rows = client.state.db.all("SELECT * FROM model_delivery")
    assert [(r["model"], r["task_id"]) for r in rows] == [("fake/m", out["task_id"])]
    assert 1400 <= rows[0]["ms"] < 5000
