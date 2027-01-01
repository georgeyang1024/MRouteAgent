"""ADR 0143; spec §4.4–4.6: shared refs fixture, {shared} prompt, uploads and links."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import shared
from mrouteagent.app import State, create_app

FIXTURE = Path(__file__).with_name("shared_refs.json")


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text(encoding="utf-8"))["detect"],
                         ids=lambda c: c["text"][:28])
def test_detect_refs_shared_fixture(case, tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    for rel in case["files"]:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    assert shared.detect_refs(d, case["text"]) == case["expect"]


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text(encoding="utf-8"))["rewrite"],
                         ids=lambda c: c["text"][:28])
def test_rewrite_links_shared_fixture(case):
    assert shared.rewrite_links(case["text"], case["files"], "aaaa", "http://example.com") == case["expect"]


def test_shared_prompt_snapshot_has_placeholder_and_upload_message(tmp_path):
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    fake = FakeLLM({"m": [sse("报告已生成：report.html")]})
    s.agent.http = fake.client()
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    share_id = shared.ensure_share_id(s.db, sid)
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    c = TestClient(create_app(s))
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    up = c.post(f"/api/sessions/{sid}/shared-files",
                files={"file": ("input.txt", b"data", "text/plain")}, headers=panel)
    assert up.status_code == 200
    msg = c.post(f"/api/sessions/{sid}/messages",
                 json={"text": "处理附件", "shared_files": ["input.txt"]}, headers=panel)
    assert msg.status_code == 200
    sent = fake.requests[-1]["messages"][-1]["content"]
    assert "<uploaded_files>" in sent and "input.txt" in sent and str(d / "input.txt") in sent
    # {shared} appears at render time, never as a real session id in stored snapshots
    ver = s.db.one("SELECT content FROM system_prompts LIMIT 1")
    assert "{shared}" not in (ver or {}).get("content", "")
    # final reply recognition and share_id on read output
    import time
    for _ in range(50):
        t = s.db.one("SELECT * FROM tasks WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (sid,))
        if t and t["status"] == "succeeded":
            break
        time.sleep(0.05)
    s.tasks.wait_shared_detection(5)
    t = s.db.get_task(t["id"])
    assert t["status"] == "succeeded" and json.loads(t["shared_files"]) == ["report.html"]
    got = c.get(f"/api/tasks/{t['id']}", params={"shared_links": "1"}, headers=panel).json()
    assert got["share_id"] == share_id
    assert f"http://testserver/shared/{share_id}/report.html" in got["result"]
    no_token = c.get(f"/api/tasks/{t['id']}", params={"shared_links": "1"}).json()
    assert no_token["share_id"] == "" and f"/shared/{share_id}/" not in no_token["result"]
    # MCP tool result always carries full links; internal wait/status stays plain.
    from mrouteagent import tasktools
    mcp_text = tasktools.replace_shared_links("报告：report.html", t,
                                              base="http://example.com", share_id=share_id)
    assert f"http://example.com/shared/{share_id}/report.html" in mcp_text
    assert share_id not in tasktools.render_task(t["id"], t)
    # reopening clears shared_files
    s.db.update_task(t["id"], status="running", shared_files="[]")
    assert json.loads(s.db.get_task(t["id"])["shared_files"]) == []
    s.db.close()


def test_remote_turn_skips_shared_detection(tmp_path):
    s = State(tmp_path / "data.db")
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    s.db.insert_task("rcpt_remote", "hi", str(tmp_path), "panel", sid, "chat",
                     meta={"remote_agent": {"name": "x", "url": "http://remote.example",
                                            "protocol": "1.0"}})
    s.tasks._finish("rcpt_remote", "succeeded", result="见 report.html")
    row = s.db.get_task("rcpt_remote")
    assert row["status"] == "succeeded" and json.loads(row["shared_files"]) == []
    assert not any(e["type"] == "shared_files" for e in s.db.list_events("rcpt_remote"))
    s.db.close()


def test_detection_writes_back_atomically_and_reopen_is_not_overwritten(tmp_path):
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    fake = FakeLLM({"m": [sse("报告已生成：report.html")]})
    s.agent.http = fake.client()
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    c = TestClient(create_app(s))
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    assert c.post(f"/api/sessions/{sid}/messages", json={"text": "处理"}, headers=panel).status_code == 200
    import time
    for _ in range(100):
        t = s.db.one("SELECT * FROM tasks WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (sid,))
        if t and t["status"] == "succeeded":
            break
        time.sleep(0.02)
    s.tasks.wait_shared_detection(5)
    t = s.db.get_task(t["id"])
    assert json.loads(t["shared_files"]) == ["report.html"]
    # The terminal status event carries the result (spec §4.6).
    events = s.db.list_events(t["id"])
    status_events = [e for e in events if e["type"] == "status" and e["data"].get("status") == "succeeded"]
    assert status_events and status_events[-1]["data"].get("result") == "报告已生成：report.html"
    # Reopened task (status running, result None, shared_files cleared): a late
    # detection for the old final state must not overwrite the cleared value.
    old_finished = t["finished_at"]
    s.db.update_task(t["id"], status="running", result=None, shared_files="[]", finished_at=None)
    late = s.tasks._detect_shared_worker(t["id"], sid, "报告已生成：report.html",
                                         "succeeded", old_finished, None)
    assert late == []
    assert json.loads(s.db.get_task(t["id"])["shared_files"]) == []
    s.db.close()


def test_ensure_shared_files_helper_and_turns_shared_links(tmp_path):
    s = State(tmp_path / "data.db")
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    share_id = shared.ensure_share_id(s.db, sid)
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    s.db.insert_task("rcpt_turn", "hi", str(tmp_path), "panel", sid, "chat")
    s.db.update_task("rcpt_turn", status="succeeded", result="见 report.html",
                     shared_files=json.dumps(["report.html"]), finished_at=10.0)
    c = TestClient(create_app(s))
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    got = c.get(f"/api/sessions/{sid}/turns", params={"shared_links": "1"}, headers=panel)
    assert got.status_code == 200, got.text
    item = got.json()["items"][0]
    assert item["result"] == f"见 [report.html](http://testserver/shared/{share_id}/report.html)"
    assert got.json()["session"]["share_id"] == share_id
    raw = c.get(f"/api/sessions/{sid}/turns", headers=panel).json()["items"][0]
    assert raw["result"] == "见 report.html"
    no_token = c.get(f"/api/sessions/{sid}/turns", params={"shared_links": "1"}).json()
    assert no_token["items"][0]["result"] == "见 report.html"
    assert no_token["session"]["share_id"] == ""
    # GET /api/sessions/{id}?shared_links=1 rewrites its task results too.
    sess = c.get(f"/api/sessions/{sid}", params={"shared_links": "1"}, headers=panel).json()
    assert f"http://testserver/shared/{share_id}/report.html" in sess["tasks"][0]["result"]
    assert sess["share_id"] == share_id
    raw_sess = c.get(f"/api/sessions/{sid}", headers=panel).json()
    assert raw_sess["tasks"][0]["result"] == "见 report.html"
    anon_sess = c.get(f"/api/sessions/{sid}", params={"shared_links": "1"}).json()
    assert anon_sess["share_id"] == "" and anon_sess["tasks"][0]["result"] == "见 report.html"
    s.db.close()


async def test_mcp_results_rewrite_shared_links_but_internal_stay_plain(tmp_path):
    s = State(tmp_path / "data.db")
    s.db.set_setting("public_url", "http://example.com")
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    share_id = shared.ensure_share_id(s.db, sid)
    s.db.insert_task("rcpt_mcp", "hi", str(tmp_path), "panel", sid, "chat")
    s.db.update_task("rcpt_mcp", status="succeeded", result="报告：report.html",
                     shared_files=json.dumps(["report.html"]), finished_at=10.0)
    external = await s.tasks.tools.call("status", {"ids": ["rcpt_mcp"]}, caller="mcp-client", settings={})
    text, is_error = external
    assert not is_error
    assert f"http://example.com/shared/{share_id}/report.html" in text
    internal = await s.tasks.tools.call(
        "status", {"ids": ["rcpt_mcp"]}, caller="panel", cwd=str(tmp_path),
        parent={"id": "rcpt_parent", "session_id": sid}, settings={})
    itext, ierror = internal
    assert not ierror
    assert "http://example.com/shared/" not in itext and "report.html" in itext
    assert share_id not in itext
    s.db.close()


def test_webhook_task_endpoint_shared_fields_and_links(tmp_path):
    s = State(tmp_path / "data.db")
    s.db.set_setting("assistant_enabled", True)
    api_tok = s.db.create_token("pusher", api=True, panel=False)["token"]
    adm = s.db.create_token("adm-api", api=True, admin=True)["token"]
    sid = s.tasks.create_session(str(tmp_path), source="chat", caller="assistant")
    share_id = shared.ensure_share_id(s.db, sid)
    s.db.insert_task("rcpt_wh", "hi", str(tmp_path), "assistant", sid, "chat")
    s.db.update_task("rcpt_wh", status="succeeded", result="见 report.html",
                     shared_files=json.dumps(["report.html"]), finished_at=10.0)
    c = TestClient(create_app(s))
    out = c.get("/api/assistants/webhook/tasks/rcpt_wh",
                headers={"Authorization": f"Bearer {api_tok}"}).json()
    assert out["shared_files"] == ["report.html"] and out["share_id"] == ""
    assert out["result"] == "见 report.html"
    out2 = c.get("/api/assistants/webhook/tasks/rcpt_wh", params={"shared_links": "1"},
                 headers={"Authorization": f"Bearer {adm}"}).json()
    assert out2["share_id"] == share_id
    assert f"http://testserver/shared/{share_id}/report.html" in out2["result"]
    s.db.close()


def test_session_stream_terminal_status_has_result_and_rewrites_links(tmp_path):
    import socket
    import threading
    import time

    import httpx
    import uvicorn

    state = State(tmp_path / "data.db")
    sid = state.tasks.create_session(str(tmp_path), source="chat")
    share_id = shared.ensure_share_id(state.db, sid)
    state.db.insert_task("rcpt_sse", "hi", str(tmp_path), "panel", sid, "chat")
    state.db.update_task("rcpt_sse", status="succeeded", result="见 report.html",
                         shared_files=json.dumps(["report.html"]), finished_at=10.0)
    state.db.add_event("rcpt_sse", "status", {"status": "succeeded", "result": "见 report.html"})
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
    assert server.started
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10,
                          headers=headers, trust_env=False) as api:
            with api.stream("GET", f"/api/sessions/{sid}/stream",
                            params={"shared_links": "1"}) as r:
                assert r.status_code == 200
                evs = []
                for line in r.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    evs.append(ev)
                    if ev.get("type") == "caught_up":
                        break
            status_ev = next(e for e in evs if e.get("type") == "status")
            assert status_ev["data"]["status"] == "succeeded"
            assert f"http://127.0.0.1:{port}/shared/{share_id}/report.html" in status_ev["data"]["result"]
            with api.stream("GET", f"/api/sessions/{sid}/stream") as r:
                evs2 = []
                for line in r.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    ev = json.loads(line[6:])
                    evs2.append(ev)
                    if ev.get("type") == "caught_up":
                        break
            status_raw = next(e for e in evs2 if e.get("type") == "status")
            assert status_raw["data"]["result"] == "见 report.html"
    finally:
        server.should_exit = True
        thread.join(5)
        state.db.close()
