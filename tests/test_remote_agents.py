"""票 14：远程 A2A 自定义 Agent（spec 0149；ADR 0149）。

Covers the table/CRUD/no-token-echo/URL validation, card probing and protocol
validation (1.0 and 0.3.0 mocks), run_turn mapping/cancel/timeout/no-retry,
session restrictions, team delivered-member rules, model field hygiene,
A2A catalog exclusion and computer backends (R1–R8).
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import a2a, agents, remote_agent, skills
from mrouteagent.app import State, create_app
from mrouteagent.tasktools import TaskMessageError

FINAL = ("succeeded", "failed", "over_limit", "cancelled")
AGENT_YAML = "description: 本地测试 agent\nicon: 🤖\n"


# -- helpers -------------------------------------------------------------------

def write_agent(directory, name, text=AGENT_YAML):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.03)
    raise AssertionError("condition not met")


def wait_task(client, task_id, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] in FINAL:
            return task
        time.sleep(0.03)
    raise AssertionError(f"task {task_id} did not finish")


@contextmanager
def serve(factory):
    """Run a factory(base_url) -> ASGI app on a random localhost port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    app = factory(base)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "mock server did not start"
    try:
        yield base, app
    finally:
        server.should_exit = True
        thread.join(10)


def closed_port_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    proj = tmp_path / "proj"
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    (proj / ".git").mkdir(parents=True)
    (proj / ".agents" / "agents").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(data / "skills"))
    monkeypatch.setattr(remote_agent, "POLL_EVERY_S", 0.05)
    state = State(data / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("local answer")]})
    state.agent.http = fake.client()
    state.fake = fake
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.fake = fake
        c.layout = {"data": data, "proj": proj}
        yield c
    state.db.close()


def create_remote(client, name="remote1", url="http://127.0.0.1:9", protocol="1.0", **kw):
    body = {"name": name, "url": url, "protocol": protocol, **kw}
    return client.post("/api/agents/remote", json=body)


def new_remote_session(client, agent, **extra):
    r = client.post("/api/sessions", json={"cwd": str(client.layout["proj"]), "agent": agent, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# -- mock A2A servers ----------------------------------------------------------

class MockRemote:
    """A tiny A2A JSON-RPC server for 1.0 and 0.3 (legacy card)."""

    def __init__(self, protocol="1.0", card="normal"):
        self.protocol = protocol
        self.card_kind = card  # normal | nover | legacy_nover
        self.mode = "working_then_complete"
        self.reply = "remote reply"
        self.status_text = "status message"
        self.fail_text = "remote failed detail\nsecond line"
        self.token = ""
        self.task_id = "rt-1"
        self.poll_complete_at = 2
        self.lock = threading.Lock()
        self.headers = []
        self.card_headers = []
        self.methods = []
        self.messages = []
        self.sends = 0
        self.gets = 0
        self.cancels = 0
        self.canceled = False
        self.send_seen = threading.Event()
        self.cancel_seen = threading.Event()

    def _auth_ok(self, request: Request) -> bool:
        if not self.token:
            return True
        return (request.headers.get("authorization") or "") == f"Bearer {self.token}"

    def _card(self, base):
        skills = [{"id": "chat", "name": "Chat", "description": "talk", "tags": ["mock"]}]
        if self.protocol == "1.0":
            iface = {"url": base, "protocolBinding": "JSONRPC"}
            if self.card_kind != "nover":
                iface["protocolVersion"] = "1.0"
            return {"name": "Mock 1.0", "description": "mock one point oh", "version": "1.2.3",
                    "supportedInterfaces": [iface],
                    "capabilities": {"streaming": False, "pushNotifications": False},
                    "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
                    "skills": skills}
        card = {"name": "Mock 0.3", "description": "mock zero three", "version": "0.9.0",
                "url": base, "preferredTransport": "JSONRPC",
                "capabilities": {"streaming": False, "pushNotifications": False},
                "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
                "skills": skills}
        if self.card_kind != "legacy_nover":
            card["protocolVersion"] = "0.3"
        return card

    def build(self, base):
        app = FastAPI()
        mock = self

        @app.get("/.well-known/agent-card.json")
        def card(request: Request):
            with mock.lock:
                mock.card_headers.append({k.lower(): v for k, v in request.headers.items()})
            if not mock._auth_ok(request):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return mock._card(base)

        @app.post("/")
        async def rpc(request: Request):
            if mock.protocol == "1.0":
                return await mock._rpc10(request)
            return await mock._rpc03(request)

        return app

    def _record(self, request, body):
        with self.lock:
            self.headers.append({k.lower(): v for k, v in request.headers.items()})
            self.methods.append(body.get("method"))

    def _task10(self, state, task_id=None, context_id=""):
        status = {"state": f"TASK_STATE_{state}"}
        obj = {"id": task_id or self.task_id, "contextId": context_id, "status": status}
        if state == "COMPLETED":
            status["message"] = {"messageId": "sm", "role": "ROLE_AGENT",
                                 "parts": [{"text": self.status_text}]}
            obj["artifacts"] = [{"artifactId": "a1", "parts": [{"text": self.reply}]}]
        elif state in ("FAILED", "REJECTED"):
            status["message"] = {"messageId": "sm", "role": "ROLE_AGENT",
                                 "parts": [{"text": self.fail_text}]}
        elif state in ("INPUT_REQUIRED", "AUTH_REQUIRED"):
            status["message"] = {"messageId": "sm", "role": "ROLE_AGENT",
                                 "parts": [{"text": "need more"}]}
        return obj

    def _task03(self, state, task_id=None, context_id=""):
        st = state.lower().replace("_", "-")
        status = {"state": st}
        obj = {"kind": "task", "id": task_id or self.task_id, "contextId": context_id, "status": status}
        if state == "COMPLETED":
            status["message"] = {"kind": "message", "messageId": "sm", "role": "agent",
                                 "parts": [{"kind": "text", "text": self.status_text}]}
            obj["artifacts"] = [{"artifactId": "a1", "parts": [{"kind": "text", "text": self.reply}]}]
        elif state in ("FAILED", "REJECTED"):
            status["message"] = {"kind": "message", "messageId": "sm", "role": "agent",
                                 "parts": [{"kind": "text", "text": self.fail_text}]}
        elif state in ("INPUT_REQUIRED", "AUTH_REQUIRED"):
            status["message"] = {"kind": "message", "messageId": "sm", "role": "agent",
                                 "parts": [{"kind": "text", "text": "need more"}]}
        return obj

    def _send10(self, context_id):
        if self.mode == "sync_message":
            return {"message": {"messageId": "reply-1", "role": "ROLE_AGENT", "contextId": context_id,
                                "parts": [{"text": self.reply}]}}
        state = {"working_then_complete": "WORKING", "hang": "WORKING",
                 "failed": "FAILED", "rejected": "REJECTED", "canceled": "CANCELED",
                 "input_required": "INPUT_REQUIRED", "auth_required": "AUTH_REQUIRED",
                 "completed": "COMPLETED"}.get(self.mode, "WORKING")
        return {"task": self._task10(state, context_id=context_id)}

    def _send03(self, context_id):
        if self.mode == "sync_message":
            return {"kind": "message", "messageId": "reply-1", "role": "agent", "contextId": context_id,
                    "parts": [{"kind": "text", "text": self.reply}]}
        state = {"working_then_complete": "WORKING", "hang": "WORKING",
                 "failed": "FAILED", "rejected": "REJECTED", "canceled": "CANCELED",
                 "input_required": "INPUT_REQUIRED", "auth_required": "AUTH_REQUIRED",
                 "completed": "COMPLETED"}.get(self.mode, "WORKING")
        return self._task03(state, context_id=context_id)

    async def _rpc10(self, request):
        body = await request.json()
        self._record(request, body)
        if not self._auth_ok(request):
            return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                                 "error": {"code": -32000, "message": "unauthorized"}}, status_code=401)
        method = body.get("method")
        params = body.get("params") or {}
        with self.lock:
            if method == "SendMessage":
                self.sends += 1
                msg = params.get("message") or {}
                self.messages.append(msg)
                self.send_seen.set()
                result = self._send10(msg.get("contextId") or "")
            elif method == "GetTask":
                self.gets += 1
                result = self._get_result10(params.get("id") or self.task_id)
            elif method == "CancelTask":
                self.cancels += 1
                self.canceled = True
                self.cancel_seen.set()
                result = self._task10("CANCELED", task_id=params.get("id") or self.task_id)
            else:
                result = {}
        return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}

    def _get_result10(self, task_id):
        if self.mode == "hang":
            return self._task10("CANCELED" if self.canceled else "WORKING", task_id=task_id)
        if self.mode == "working_then_complete":
            state = "COMPLETED" if self.gets >= self.poll_complete_at else "WORKING"
            return self._task10(state, task_id=task_id)
        state = {"failed": "FAILED", "rejected": "REJECTED", "canceled": "CANCELED",
                 "input_required": "INPUT_REQUIRED", "auth_required": "AUTH_REQUIRED",
                 "completed": "COMPLETED"}.get(self.mode, "WORKING")
        return self._task10(state, task_id=task_id)

    async def _rpc03(self, request):
        body = await request.json()
        self._record(request, body)
        if not self._auth_ok(request):
            return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                                 "error": {"code": -32000, "message": "unauthorized"}}, status_code=401)
        method = body.get("method")
        params = body.get("params") or {}
        with self.lock:
            if method == "message/send":
                self.sends += 1
                msg = params.get("message") or {}
                self.messages.append(msg)
                self.send_seen.set()
                result = self._send03(msg.get("contextId") or "")
            elif method == "tasks/get":
                self.gets += 1
                result = self._get_result03(params.get("id") or self.task_id)
            elif method == "tasks/cancel":
                self.cancels += 1
                self.canceled = True
                self.cancel_seen.set()
                result = self._task03("CANCELED", task_id=params.get("id") or self.task_id)
            else:
                result = {}
        return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}

    def _get_result03(self, task_id):
        if self.mode == "hang":
            return self._task03("CANCELED" if self.canceled else "WORKING", task_id=task_id)
        if self.mode == "working_then_complete":
            state = "COMPLETED" if self.gets >= self.poll_complete_at else "WORKING"
            return self._task03(state, task_id=task_id)
        state = {"failed": "FAILED", "rejected": "REJECTED", "canceled": "CANCELED",
                 "input_required": "INPUT_REQUIRED", "auth_required": "AUTH_REQUIRED",
                 "completed": "COMPLETED"}.get(self.mode, "WORKING")
        return self._task03(state, task_id=task_id)


def probe_errors_app(base):
    """Card endpoint scenarios under path prefixes."""
    app = FastAPI()

    @app.get("/{scenario}/.well-known/agent-card.json")
    async def card(scenario: str, request: Request):
        skills = [{"id": "chat", "name": "Chat", "description": "talk", "tags": ["mock"]}]
        if scenario == "ok10":
            return {"name": "Ok 1.0", "description": "one", "version": "1.0.0",
                    "supportedInterfaces": [{"url": f"{base}/ok10", "protocolBinding": "JSONRPC",
                                             "protocolVersion": "1.0"}],
                    "capabilities": {"streaming": False}, "skills": skills}
        if scenario == "ok03":
            return {"name": "Ok 0.3", "description": "zero", "version": "0.9.0",
                    "protocolVersion": "0.3", "url": f"{base}/ok03", "preferredTransport": "JSONRPC",
                    "capabilities": {"streaming": False, "pushNotifications": False}, "skills": skills}
        if scenario == "nover10":
            return {"name": "NoVer 1.0", "description": "noversion", "version": "1.0.0",
                    "supportedInterfaces": [{"url": f"{base}/nover10", "protocolBinding": "JSONRPC"}],
                    "capabilities": {"streaming": False}, "skills": skills}
        if scenario == "legacy_nover":
            return {"name": "Legacy NoVer", "description": "old", "version": "0.1.0",
                    "url": f"{base}/legacy_nover", "preferredTransport": "JSONRPC",
                    "capabilities": {"streaming": False, "pushNotifications": False}, "skills": skills}
        if scenario == "notjson":
            return HTMLResponse("<html><body>not a card</body></html>")
        if scenario == "redirect":
            return RedirectResponse("/ok10/.well-known/agent-card.json", status_code=302)
        if scenario == "unauth":
            return JSONResponse({"error": "no"}, status_code=401)
        if scenario == "forbid":
            return JSONResponse({"error": "no"}, status_code=403)
        if scenario == "error500":
            return JSONResponse({"error": "boom"}, status_code=500)
        if scenario == "slow":
            await asyncio.sleep(0.6)
            return {"name": "Slow", "description": "", "version": "1.0",
                    "supportedInterfaces": [{"url": f"{base}/slow", "protocolBinding": "JSONRPC",
                                             "protocolVersion": "1.0"}], "skills": []}
        if scenario == "big":
            return Response(json.dumps({"name": "Big", "description": "x" * (300 * 1024),
                                        "supportedInterfaces": [{"url": base, "protocolBinding": "JSONRPC",
                                                                 "protocolVersion": "1.0"}]}),
                            media_type="application/json")
        if scenario == "token":
            if (request.headers.get("authorization") or "") != "Bearer sekret":
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return {"name": "Token Agent", "description": "secret ok", "version": "1.0.0",
                    "supportedInterfaces": [{"url": f"{base}/token", "protocolBinding": "JSONRPC",
                                             "protocolVersion": "1.0"}], "skills": skills}
        return JSONResponse({"error": "not found"}, status_code=404)

    return app


# -- R1: CRUD / validation / merge / detail / no token echo -----------------------

def test_remote_crud_and_token_never_echoed(client):
    assert client.get("/api/agents/remote").json() == []
    secret = "super-secret-token-123"
    r = create_remote(client, name="alpha", url="https://example.com/a2a/agents/alpha/",
                      protocol="1.0", token=secret, display_name="", icon="", description=" d ")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["name"] == "alpha" and body["display_name"] == "alpha"
    assert body["icon"] == "🤖" and body["description"] == "d"
    assert body["url"] == "https://example.com/a2a/agents/alpha"
    assert body["protocol"] == "1.0" and body["has_token"] is True
    assert "token" not in body and secret not in r.text
    assert isinstance(body["created_at"], (int, float)) and isinstance(body["updated_at"], (int, float))

    listed = client.get("/api/agents/remote")
    assert listed.status_code == 200
    rows = listed.json()
    assert [row["name"] for row in rows] == ["alpha"]
    assert "token" not in rows[0] and secret not in listed.text

    # GET /api/agents merge
    merged = client.get("/api/agents", params={"cwd": str(client.layout["proj"])}).json()
    item = next(a for a in merged["items"] if a["name"] == "alpha")
    assert item["source"] == "remote" and item["kind"] == "remote"
    assert item["ok"] is True and item["status"] == "ok" and item["system"] is False
    assert item["remote"] == {"url": "https://example.com/a2a/agents/alpha", "protocol": "1.0",
                              "has_token": True}
    assert item["model"] is None and item["computer"] is None and item["parent"] == ""
    assert item["shadowed"] is False and item["a2a"] is False and item["internal"] is False
    assert item["url"] == "https://example.com/a2a/agents/alpha" and item["has_token"] is True
    assert "token" not in item and secret not in json.dumps(merged)
    assert set(item["used"]) == {"integration", "assistant", "sessions", "running_tasks"}

    # pinned detail shape
    detail = client.get("/api/agents/alpha")
    assert detail.status_code == 200, detail.text
    d = detail.json()
    assert d == {
        "name": "alpha", "kind": "remote", "source": "remote", "display_name": "alpha",
        "icon": "🤖", "description": "d",
        "brief": {"name": "alpha", "display_name": "alpha", "icon": "🤖", "description": "d",
                  "status": "ok", "error": "", "source": "remote", "computer": None,
                  "remote": {"url": "https://example.com/a2a/agents/alpha", "protocol": "1.0",
                             "has_token": True}},
        "remote": {"url": "https://example.com/a2a/agents/alpha", "protocol": "1.0", "has_token": True},
        "model": None, "computer": None, "parent": "", "config": None, "keys": {},
        "note": "远程 A2A Agent 没有本地定义；在自定义 Agent 页编辑远程记录",
    }
    assert secret not in detail.text
    raw = client.get("/api/agents/alpha/raw")
    assert raw.status_code == 400 and raw.json()["detail"] == "远程 A2A Agent 没有本地定义"
    preview = client.get("/api/agents/alpha/preview")
    assert preview.status_code == 400 and preview.json()["detail"] == "远程 A2A Agent 没有本地提示词"

    # PUT keeps omitted fields, token "" clears, token value replaces
    r = client.put("/api/agents/remote/alpha", json={"display_name": "Alpha Two", "description": "x2"})
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["ok"] is True and up["display_name"] == "Alpha Two" and up["description"] == "x2"
    assert up["url"] == "https://example.com/a2a/agents/alpha" and up["protocol"] == "1.0"
    assert up["has_token"] is True and secret not in r.text
    r = client.put("/api/agents/remote/alpha", json={"token": ""})
    assert r.status_code == 200 and r.json()["has_token"] is False
    r = client.put("/api/agents/remote/alpha", json={"token": "next-secret"})
    assert r.status_code == 200 and r.json()["has_token"] is True and "next-secret" not in r.text
    assert "next-secret" not in client.get("/api/agents/remote").text
    assert client.put("/api/agents/remote/alpha", json={"name": "other"}).status_code == 400
    assert client.put("/api/agents/remote/alpha", json={"name": ""}).status_code == 400
    assert client.put("/api/agents/remote/alpha", json={"name": "alpha", "icon": "🌐"}).status_code == 200
    assert client.put("/api/agents/remote/nope", json={"icon": "🌐"}).status_code == 404

    # duplicate remote name (case-insensitive) and invalid names
    assert create_remote(client, name="ALPHA").status_code == 400
    for bad in ("main", "Main", "bad name", "a" * 65, "中文名", ""):
        assert create_remote(client, name=bad).status_code == 400, bad

    # field limits
    assert create_remote(client, name="l1", display_name="x" * 61).status_code == 400
    assert create_remote(client, name="l2", icon="x" * 9).status_code == 400
    assert create_remote(client, name="l3", description="x" * 201).status_code == 400
    assert create_remote(client, name="l4", token="x" * 513).status_code == 400
    assert create_remote(client, name="l5", protocol="2.0").status_code == 400
    assert create_remote(client, name="l6", protocol="").status_code == 400
    for bad_token in ("bad\ntoken", "bad\r\ntoken", " leading", "trailing ", "bad\x01token"):
        r = create_remote(client, name="ltok", token=bad_token)
        assert r.status_code == 400, bad_token
    # L-05: the brief carries the remote summary so the session chip can show the URL
    assert client.get("/api/agents/alpha").json()["brief"]["remote"]["url"] == \
        "https://example.com/a2a/agents/alpha"

    # delete and missing behaviour
    assert client.delete("/api/agents/remote/alpha").json() == {"ok": True}
    assert client.delete("/api/agents/remote/alpha").status_code == 404
    assert all(row["name"] != "alpha" for row in client.get("/api/agents/remote").json())
    assert client.get("/api/agents/alpha").status_code == 404


def test_remote_write_permissions(client):
    assert client.get("/api/agents/remote", headers={"Authorization": ""}).status_code == 200
    r = client.post("/api/agents/remote", json={"name": "x", "url": "http://h", "protocol": "1.0"},
                    headers={"Authorization": ""})
    assert r.status_code == 401
    no_panel = client.state.db.create_token("nopanel", api=True, panel=False)["token"]
    r = client.post("/api/agents/remote", json={"name": "x", "url": "http://h", "protocol": "1.0"},
                    headers={"Authorization": f"Bearer {no_panel}"})
    assert r.status_code == 403
    r = client.post("/api/agents/remote/probe", json={"url": "http://h", "protocol": "1.0"},
                    headers={"Authorization": f"Bearer {no_panel}"})
    assert r.status_code == 403
    r = client.post("/api/agents/remote/probe", json={"url": "http://h", "protocol": "1.0"},
                    headers={"Authorization": ""})
    assert r.status_code == 401


def test_remote_url_validation_and_normalization(client):
    bad = [
        "", "ftp://host", "host.example.com", "http://", "http://u:p@host/x",
        "http://host/x?y=1", "http://host/x#frag", "http://host/a b", 'http://host/a"b',
        "http://host/a\\b", "http://host/(x)", "http://host/a<b", "http://host/\x01",
        "http://host:99999", "http://host:abc", "http://host/a/../b", "http://host//a",
        "http://999.1.1.1", "http://[notv6]:1", "http://host/a\t", "http://host/a\u200bb",
    ]
    for i, url in enumerate(bad):
        r = create_remote(client, name=f"bad{i}", url=url)
        assert r.status_code == 400, (url, r.status_code, r.text)
    good = [
        ("http://localhost/", "http://localhost"),
        ("https://127.0.0.1:8730///", "https://127.0.0.1:8730"),
        ("http://[::1]:9000/x/", "http://[::1]:9000/x"),
        ("https://host.example/a2a/agents/name", "https://host.example/a2a/agents/name"),
    ]
    for i, (url, expected) in enumerate(good):
        r = create_remote(client, name=f"good{i}", url=url)
        assert r.status_code == 200, (url, r.text)
        assert r.json()["url"] == expected
    assert client.get("/api/agents/remote").json() == sorted(client.get("/api/agents/remote").json(),
                                                             key=lambda row: row["name"])


def test_remote_name_conflicts_with_system_yaml_and_project_shadow(client):
    write_agent(client.layout["data"] / "agents", "sysone")
    assert create_remote(client, name="sysone").status_code == 400
    assert create_remote(client, name="SysOne").status_code == 400

    r = create_remote(client, name="rr1", url="http://127.0.0.1:9/rr1")
    assert r.status_code == 200, r.text
    # creating / importing a system YAML with a remote name is refused
    r = client.post("/api/agents/system", json={"name": "RR1", "yaml": AGENT_YAML})
    assert r.status_code == 400
    assert client.post("/api/agents/system", json={"name": "rr1", "yaml": AGENT_YAML}).status_code == 400
    outside = client.layout["data"] / "rr1.yaml"
    outside.write_text(AGENT_YAML, encoding="utf-8")
    r = client.post("/api/agents/import", json={"path": str(outside)})
    assert r.status_code == 400

    # project YAML of the same name shadows the remote row (but it stays listed)
    write_agent(client.layout["proj"] / ".agents" / "agents", "rr1")
    out = client.get("/api/agents", params={"cwd": str(client.layout["proj"])}).json()
    rows = [a for a in out["items"] if a["name"] == "rr1"]
    project = next(a for a in rows if a["source"] == "project")
    remote = next(a for a in rows if a["source"] == "remote")
    assert remote["shadowed"] is True and remote["ok"] is True
    assert project["ok"] is True
    # detail and resolution use the project file, not the remote record
    detail = client.get("/api/agents/rr1", params={"cwd": str(client.layout["proj"])})
    assert detail.status_code == 200 and detail.json().get("kind") != "remote"
    session = new_remote_session(client, "rr1")
    assert session["agent_info"]["source"] == "project"


# -- R2: probe -------------------------------------------------------------------

def test_probe_success_and_protocol_validation(client):
    with serve(probe_errors_app) as (base, _app):
        def probe(scenario, protocol, **extra):
            return client.post("/api/agents/remote/probe",
                               json={"url": f"{base}/{scenario}", "protocol": protocol, **extra})

        r = probe("ok10", "1.0")
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True
        card = out["card"]
        assert card["name"] == "Ok 1.0" and card["description"] == "one"
        assert card["version"] == "1.0.0" and card["protocol"] == "1.0"
        assert card["skills"][0]["name"] == "Chat"

        out = probe("ok03", "0.3.0").json()
        assert out["ok"] is True and out["card"]["name"] == "Ok 0.3"
        assert out["card"]["protocol"] == "0.3.0" and out["card"]["version"] == "0.9.0"

        # configured protocol must match the declared version (no auto upgrade)
        out = probe("ok10", "0.3.0").json()
        assert out["ok"] is False and out["reason"] == "protocol_mismatch"
        assert "0.3.0" in out["detail"] and "1.0" in out["detail"]
        out = probe("ok03", "1.0").json()
        assert out["ok"] is False and out["reason"] == "protocol_mismatch"
        assert "1.0" in out["detail"] and "0.3" in out["detail"]

        # legacy card without protocolVersion is 0.3.0
        out = probe("legacy_nover", "0.3.0").json()
        assert out["ok"] is True
        out = probe("legacy_nover", "1.0").json()
        assert out["ok"] is False and out["reason"] == "protocol_mismatch"
        assert "0.3.0" in out["detail"]

        # new-style card with interfaces but no version passes by configured version
        assert probe("nover10", "1.0").json()["ok"] is True
        assert probe("nover10", "0.3.0").json()["ok"] is True

        # invalid url is 400 with reason url; invalid protocol is 400
        r = client.post("/api/agents/remote/probe", json={"url": "ftp://host", "protocol": "1.0"})
        assert r.status_code == 400 and r.json()["reason"] == "url" and r.json()["detail"]
        r = client.post("/api/agents/remote/probe",
                        json={"url": f"{base}/ok10", "protocol": "2.0"})
        assert r.status_code == 400


def test_probe_failures_and_token_header(client, monkeypatch):
    with serve(probe_errors_app) as (base, _app):
        def probe(scenario, protocol="1.0", **extra):
            return client.post("/api/agents/remote/probe",
                               json={"url": f"{base}/{scenario}", "protocol": protocol, **extra}).json()

        assert probe("notjson")["reason"] == "not_card"
        assert probe("redirect")["reason"] == "redirect"
        r = probe("unauth")
        assert r["reason"] == "unauthorized" and "status" not in r
        r = probe("forbid")
        assert r["reason"] == "unauthorized" and "status" not in r
        r = probe("error500")
        assert r["reason"] == "status" and r["status"] == 500
        assert probe("big")["reason"] == "not_card"

        # token is sent as Bearer; it never appears in the response
        r = probe("token", token="sekret")
        assert r["ok"] is True and "sekret" not in json.dumps(r)
        r = probe("token")
        assert r["ok"] is False and r["reason"] == "unauthorized" and "sekret" not in json.dumps(r)
        r = probe("token", protocol="0.3.0", token="sekret")
        assert r["ok"] is False and r["reason"] == "protocol_mismatch" and "sekret" not in json.dumps(r)

        # connect failure against a closed port
        r = client.post("/api/agents/remote/probe", json={"url": closed_port_url(), "protocol": "1.0"})
        assert r.status_code == 200
        assert r.json()["ok"] is False and r.json()["reason"] == "connect"

        # timeout (shortened for the test)
        monkeypatch.setattr(remote_agent, "PROBE_TIMEOUT_S", 0.15)
        r = probe("slow")
        assert r["ok"] is False and r["reason"] == "timeout"


def test_probe_error_classification_for_dns_tls_certificate_and_timeout():
    def run(handler, protocol="1.0"):
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         follow_redirects=False) as http:
                return await remote_agent.probe_card("http://example.invalid/x", protocol, http=http)
        return asyncio.run(go())

    def raise_timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def raise_dns(request):
        try:
            raise socket.gaierror(11001, "getaddrinfo failed")
        except socket.gaierror as err:
            raise httpx.ConnectError("getaddrinfo failed", request=request) from err

    def raise_tls(request):
        try:
            raise ssl.SSLError("handshake failed")
        except ssl.SSLError as err:
            raise httpx.ConnectError("tls error", request=request) from err

    def raise_cert(request):
        try:
            raise ssl.SSLCertVerificationError("certificate verify failed")
        except ssl.SSLCertVerificationError as err:
            raise httpx.ConnectError("cert error", request=request) from err

    def raise_connect(request):
        raise httpx.ConnectError("connection refused", request=request)

    assert run(raise_timeout)["reason"] == "timeout"
    assert run(raise_dns)["reason"] == "dns"
    assert run(raise_tls)["reason"] == "tls"
    assert run(raise_cert)["reason"] == "certificate"
    assert run(raise_connect)["reason"] == "connect"

    def redirect(request):
        return httpx.Response(302, headers={"location": "http://other/"})

    assert run(redirect)["reason"] == "redirect"


# -- run_turn: protocols, mapping, cancel, timeout, no retry ---------------------

def run_turn_sync(remote, instruction, session_id="s1", **kwargs):
    return asyncio.run(remote_agent.run_turn(remote, instruction, session_id, **kwargs))


def test_run_turn_1_0_and_0_3_context_and_message_ids():
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        remote = {"name": "r1", "url": base, "protocol": "1.0", "token": "tok"}
        one = run_turn_sync(remote, "hello one", "sess-1", time_limit_s=5)
        assert one["status"] == "succeeded" and one["result"] == "remote reply", one
        assert one["error"] is None
        assert one["meta"]["remote_agent"]["name"] == "r1"
        assert one["meta"]["remote_agent"]["url"] == base
        assert one["meta"]["remote_agent"]["protocol"] == "1.0"
        assert one["meta"]["remote_agent"]["context_id"] == "sess-1"
        assert one["meta"]["remote_agent"]["remote_task_id"] == mock.task_id
        two = run_turn_sync(remote, "hello two", "sess-1", time_limit_s=5)
        assert two["status"] == "succeeded" and two["result"] == "remote reply"
        assert mock.sends == 2
        sent = mock.messages
        assert [m["contextId"] for m in sent] == ["sess-1", "sess-1"]
        assert sent[0]["messageId"] and sent[1]["messageId"]
        assert sent[0]["messageId"] != sent[1]["messageId"]
        assert all(m["role"] == "ROLE_USER" for m in sent)
        assert [m["parts"][0]["text"] for m in sent] == ["hello one", "hello two"]
        assert all(h.get("authorization") == "Bearer tok" for h in mock.headers)
        assert all(h.get("a2a-version") == "1.0" for h in mock.headers)
        assert mock.card_headers and mock.card_headers[0].get("authorization") == "Bearer tok"

    mock = MockRemote("0.3")
    with serve(mock.build) as (base, _app):
        remote = {"name": "r3", "url": base, "protocol": "0.3.0", "token": ""}
        out = run_turn_sync(remote, "hello old", "sess-03", time_limit_s=5)
        assert out["status"] == "succeeded" and out["result"] == "remote reply", out
        assert out["meta"]["remote_agent"]["protocol"] == "0.3.0"
        assert out["meta"]["remote_agent"]["context_id"] == "sess-03"
        assert out["meta"]["remote_agent"]["remote_task_id"] == mock.task_id
        assert mock.sends == 1 and mock.gets >= 1
        assert "message/send" in mock.methods and "tasks/get" in mock.methods
        msg = mock.messages[0]
        assert msg["contextId"] == "sess-03" and msg["messageId"]
        assert msg["role"] == "user" and msg["parts"][0]["text"] == "hello old"
        assert all(h.get("a2a-version") == "0.3" for h in mock.headers)


def test_run_turn_sync_message_reply_for_both_protocols():
    for protocol in ("1.0", "0.3.0"):
        mock = MockRemote(protocol)
        mock.mode = "sync_message"
        with serve(mock.build) as (base, _app):
            remote = {"name": "rs", "url": base, "protocol": protocol, "token": ""}
            out = run_turn_sync(remote, "hi", "sess-sync", time_limit_s=5)
            assert out["status"] == "succeeded" and out["result"] == "remote reply", (protocol, out)
            assert mock.sends == 1 and mock.gets == 0


@pytest.mark.parametrize("protocol", ["1.0", "0.3.0"])
def test_run_turn_status_mapping_and_no_retry(protocol):
    mock = MockRemote(protocol)
    with serve(mock.build) as (base, _app):
        remote = {"name": "rm", "url": base, "protocol": protocol, "token": ""}

        mock.mode = "failed"
        mock.fail_text = ("boom first line " * 40) + "\nsecond line must be dropped"
        out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
        assert out["status"] == "failed" and out["result"] is None
        assert out["error"].startswith("boom first line")
        assert len(out["error"]) <= 300 and "second line" not in out["error"]
        assert mock.sends == 1

        mock.mode = "rejected"
        out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
        assert out["status"] == "failed" and "boom first line" in out["error"]
        assert mock.sends == 2

        mock.mode = "canceled"
        out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
        assert out["status"] == "cancelled" and out["result"] is None
        assert mock.sends == 3

        for mode in ("input_required", "auth_required"):
            mock.mode = mode
            out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
            assert out["status"] == "failed"
            assert out["error"] == "远端 A2A Agent 要求补充输入/认证，第一期不支持"
        assert mock.sends == 5  # one send per turn: no automatic retry

        mock.mode = "completed"
        out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
        assert out["status"] == "succeeded" and out["result"] == "remote reply"
        assert mock.sends == 6

        mock.mode = "failed"
        mock.mode = "failed"
        mock.fail_text = "only status line"
        # status.message fallback is used when there is no artifact text
        out = run_turn_sync(remote, "x", "s-map", time_limit_s=5)
        assert out["status"] == "failed" and out["error"] == "only status line"


def test_run_turn_timeout_and_local_cancel_send_cancel_task():
    mock = MockRemote("1.0")
    mock.mode = "hang"
    with serve(mock.build) as (base, _app):
        remote = {"name": "rh", "url": base, "protocol": "1.0", "token": ""}

        # local turn timeout -> over_limit, best-effort cancel_task
        out = run_turn_sync(remote, "wait", "s-timeout", time_limit_s=0.25)
        assert out["status"] == "over_limit" and out["result"] is None
        assert mock.cancel_seen.wait(3), "mock never received CancelTask"
        assert mock.cancels == 1 and mock.sends == 1
        assert out["meta"]["remote_agent"]["remote_task_id"] == mock.task_id

        # explicit cancel event
        mock2 = MockRemote("1.0")
        mock2.mode = "hang"
        with serve(mock2.build) as (base2, _app2):
            remote2 = {"name": "rh2", "url": base2, "protocol": "1.0", "token": ""}

            async def cancel_via_event():
                event = asyncio.Event()
                task = asyncio.create_task(remote_agent.run_turn(
                    remote2, "wait", "s-cancel", time_limit_s=0, cancel=event))
                await asyncio.to_thread(mock2.send_seen.wait, 3)
                event.set()
                return await asyncio.wait_for(task, 5)

            out2 = asyncio.run(cancel_via_event())
            assert out2["status"] == "cancelled" and out2["result"] is None
            assert mock2.cancel_seen.wait(3)
            assert mock2.cancels == 1 and mock2.sends == 1

            # asyncio task cancellation (the TaskManager's own cancel path)
            mock3 = MockRemote("1.0")
            mock3.mode = "hang"
            with serve(mock3.build) as (base3, _app3):
                remote3 = {"name": "rh3", "url": base3, "protocol": "1.0", "token": ""}

                async def cancel_via_task():
                    task = asyncio.create_task(remote_agent.run_turn(
                        remote3, "wait2", "s-cancel-2", time_limit_s=0))
                    await asyncio.to_thread(mock3.send_seen.wait, 3)
                    task.cancel()
                    return await asyncio.wait_for(task, 5)

                out3 = asyncio.run(cancel_via_task())
                assert out3["status"] == "cancelled" and out3["result"] is None
                assert mock3.cancel_seen.wait(3)
                assert mock3.cancels == 1 and mock3.sends == 1


def test_run_turn_protocol_mismatch_and_connect_errors():
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        remote = {"name": "rm", "url": base, "protocol": "0.3.0", "token": "sekret"}
        out = run_turn_sync(remote, "x", "s-mismatch", time_limit_s=5)
        assert out["status"] == "failed"
        assert "0.3.0" in out["error"] and "1.0" in out["error"]
        assert "sekret" not in out["error"]
        assert mock.sends == 0

    out = run_turn_sync({"name": "down", "url": closed_port_url(), "protocol": "1.0", "token": "t"},
                        "x", "s-down", time_limit_s=5)
    assert out["status"] == "failed"
    assert out["error"] and "t" not in out["error"].replace("A2A", "")
    assert out["meta"]["remote_agent"]["remote_task_id"] == ""


def test_run_turn_unauthorized_and_auth_header():
    mock = MockRemote("1.0")
    mock.token = "sekret"
    with serve(mock.build) as (base, _app):
        out = run_turn_sync({"name": "ra", "url": base, "protocol": "1.0", "token": "wrong"},
                            "x", "s-auth", time_limit_s=5)
        assert out["status"] == "failed" and "令牌被拒" in out["error"]
        assert "wrong" not in out["error"] and "sekret" not in out["error"]
        out = run_turn_sync({"name": "ra", "url": base, "protocol": "1.0", "token": "sekret"},
                            "x", "s-auth", time_limit_s=5)
        assert out["status"] == "succeeded" and out["result"] == "remote reply"
        assert mock.card_headers[-1].get("authorization") == "Bearer sekret"
        assert mock.headers[-1].get("authorization") == "Bearer sekret"


# -- R3–R6 through the API / TaskManager -----------------------------------------

def test_chat_turn_remote_1_0_end_to_end_writes_history_without_usage(client):
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        r = create_remote(client, name="remote1", url=base, protocol="1.0", token="tok")
        assert r.status_code == 200, r.text
        sess = new_remote_session(client, "remote1")
        sid = sess["id"]
        assert sess["agent_info"]["status"] == "ok"
        assert sess["agent_info"]["source"] == "remote"
        assert sess["agent"] == "remote1"
        assert sess["model_id"] is None and sess["auto_order"] is None
        assert sess["agent_config"] is None

        usage_before = client.state.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"]
        last_before = client.state.db.get_setting("last_chat_model_id")
        fake_before = len(client.fake.requests)

        r = client.post(f"/api/sessions/{sid}/messages", json={"text": "hello remote"})
        assert r.status_code == 200, r.text
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "succeeded" and task["result"] == "remote reply", task
        assert task["models"] == [] and task["rounds"] == 0 and task["tool_calls"] == 0
        assert task["prompt_tokens"] == 0 and task["completion_tokens"] == 0
        meta = json.loads(client.state.db.get_task(task["id"])["meta"])
        assert meta["remote_agent"] == {
            "name": "remote1", "url": base, "protocol": "1.0",
            "remote_task_id": mock.task_id, "context_id": sid}
        assert mock.sends == 1
        assert mock.messages[0]["contextId"] == sid
        assert mock.messages[0]["parts"][0]["text"] == "hello remote"
        assert mock.messages[0]["role"] == "ROLE_USER"
        first_mid = mock.messages[0]["messageId"]

        history = json.loads(client.state.db.get_session(sid)["messages"])
        assert history == [{"role": "user", "content": "hello remote"},
                           {"role": "assistant", "content": "remote reply"}]
        assert client.state.db.get_session(sid)["last_model_id"] is None
        assert client.state.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"] == usage_before
        assert client.state.db.get_setting("last_chat_model_id") == last_before
        assert len(client.fake.requests) == fake_before

        # session list / info report the remote brief as ok
        listed = client.get("/api/sessions", params={"source": "chat"}).json()
        row = next(item for item in listed["items"] if item["id"] == sid)
        assert row["agent_info"]["source"] == "remote" and row["agent_info"]["status"] == "ok"
        info = client.get(f"/api/sessions/{sid}/info").json()
        assert info["agent"]["brief"]["status"] == "ok" and info["agent"]["config"] is None

        # second turn in the same session: same contextId, new messageId
        r = client.post(f"/api/sessions/{sid}/messages", json={"text": "second"})
        task2 = wait_task(client, r.json()["task_id"])
        assert task2["status"] == "succeeded"
        assert mock.messages[1]["contextId"] == sid
        assert mock.messages[1]["messageId"] != first_mid

        # appending messages / reopening a remote turn is refused
        with pytest.raises(TaskMessageError) as exc:
            client.state.tasks.send_message(task["id"], "more", sender="tester")
        assert "remote" in str(exc.value).lower() and "a2a" in str(exc.value).lower()
        result = asyncio.run(client.state.tasks.tools.call(
            "send_message", {"id": task["id"], "message": "more"}))
        assert result[1] is True and "remote" in result[0].lower()


def test_chat_turn_remote_0_3_end_to_end(client):
    mock = MockRemote("0.3")
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="remote03", url=base, protocol="0.3.0").status_code == 200
        sess = new_remote_session(client, "remote03")
        r = client.post(f"/api/sessions/{sess['id']}/messages", json={"text": "hi old"})
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "succeeded" and task["result"] == "remote reply", task
        assert mock.sends == 1 and "message/send" in mock.methods and "tasks/get" in mock.methods
        assert mock.messages[0]["contextId"] == sess["id"]
        assert mock.headers[0].get("a2a-version") == "0.3"
        meta = json.loads(client.state.db.get_task(task["id"])["meta"])
        assert meta["remote_agent"]["protocol"] == "0.3.0"


def test_remote_turn_against_this_service_http_json_1_0(client):
    rdir = client.layout["data"] / "remote-a2a"
    rdir.mkdir(parents=True)
    rstate = State(rdir / "data.db")
    add_model(rstate.db, "m")
    rstate.agent.http = FakeLLM({"m": [sse("a2a answer")]}).client()
    rstate.db.set_setting("a2a_main", True)
    a2a_token = rstate.db.create_token("we:hook", api=True)["token"]
    app = create_app(rstate)
    try:
        with serve(lambda _base: app) as (base, _):
            r = create_remote(client, name="selfa2a", url=base, protocol="1.0", token=a2a_token)
            assert r.status_code == 200, r.text
            probe = client.post("/api/agents/remote/probe",
                                json={"url": base, "protocol": "1.0", "token": a2a_token})
            assert probe.status_code == 200 and probe.json()["ok"] is True, probe.text
            assert probe.json()["card"]["protocol"] == "1.0"
            assert a2a_token not in probe.text
            sess = new_remote_session(client, "selfa2a")
            r = client.post(f"/api/sessions/{sess['id']}/messages", json={"text": "hello via http+json"})
            task = wait_task(client, r.json()["task_id"], timeout=20)
            assert task["status"] == "succeeded" and task["result"] == "a2a answer", task
            meta = json.loads(client.state.db.get_task(task["id"])["meta"])
            assert meta["remote_agent"]["context_id"] == sess["id"]
            assert meta["remote_agent"]["remote_task_id"]
    finally:
        try:
            rstate.db.close()
        except Exception:
            pass


def test_remote_failed_and_timeout_through_api(client):
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="rfail", url=base, protocol="1.0").status_code == 200
        sess = new_remote_session(client, "rfail")
        mock.mode = "failed"
        r = client.post(f"/api/sessions/{sess['id']}/messages", json={"text": "x"})
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "failed" and "remote failed detail" in task["error"]
        assert mock.sends == 1  # no retry
        history = json.loads(client.state.db.get_session(sess["id"])["messages"])
        assert history == [{"role": "user", "content": "x"}]  # failure writes user only
        meta = json.loads(client.state.db.get_task(task["id"])["meta"])
        assert meta["remote_agent"]["remote_task_id"] == mock.task_id

        # timeout through the task's time limit -> over_limit + cancel_task
        mock2 = MockRemote("1.0")
        mock2.mode = "hang"
        with serve(mock2.build) as (base2, _app2):
            assert create_remote(client, name="rhang", url=base2, protocol="1.0").status_code == 200
            sess2 = new_remote_session(client, "rhang")
            client.state.db.set_setting("chat_timeout_s", 0.3)
            r = client.post(f"/api/sessions/{sess2['id']}/messages", json={"text": "wait"})
            task2 = wait_task(client, r.json()["task_id"])
            assert task2["status"] == "over_limit", task2
            assert mock2.cancel_seen.wait(3)
            assert mock2.cancels == 1 and mock2.sends == 1
            history2 = json.loads(client.state.db.get_session(sess2["id"])["messages"])
            assert history2 == [{"role": "user", "content": "wait"}]
            assert task2["models"] == [] and task2["rounds"] == 0


def test_local_cancel_of_remote_turn_cancels_remote_and_marks_cancelled(client):
    mock = MockRemote("1.0")
    mock.mode = "hang"
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="rcancel", url=base, protocol="1.0").status_code == 200
        sess = new_remote_session(client, "rcancel")
        r = client.post(f"/api/sessions/{sess['id']}/messages", json={"text": "long"})
        tid = r.json()["task_id"]
        assert mock.send_seen.wait(5), "remote never received the message"
        cancel = client.post(f"/api/tasks/{tid}/cancel")
        assert cancel.status_code == 200, cancel.text
        task = wait_task(client, tid, timeout=10)
        assert task["status"] == "cancelled", task
        assert mock.cancel_seen.wait(5), "remote never received CancelTask"
        assert mock.cancels == 1 and mock.sends == 1
        history = json.loads(client.state.db.get_session(sess["id"])["messages"])
        assert history == [{"role": "user", "content": "long"}]
        meta = json.loads(client.state.db.get_task(tid)["meta"])
        assert meta["remote_agent"]["remote_task_id"] == mock.task_id


def test_remote_session_restrictions_and_team_delivery_rules(client):
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="rem", url=base, protocol="1.0").status_code == 200
        write_agent(client.layout["proj"] / ".agents" / "agents", "loc")
        sess = new_remote_session(client, "rem")
        sid = sess["id"]

        # messages with attachments / shared_files / old file refs -> 400
        r = client.post(f"/api/sessions/{sid}/messages",
                        json={"text": "with image", "attachments": ["not-even-needed"]})
        assert r.status_code == 400
        r = client.post(f"/api/sessions/{sid}/messages",
                        json={"text": "with shared", "shared_files": ["a.txt"]})
        assert r.status_code == 400
        ref_text = "please read [文件 C:\\Users\\me\\secret.txt] ok"
        r = client.post(f"/api/sessions/{sid}/messages", json={"text": ref_text})
        assert r.status_code == 400
        assert r.json()["detail"] == "远程 A2A Agent 会话不支持文件引用（会泄露本机路径且远端读不到），请移除后再发"
        assert mock.sends == 0

        # upload endpoints -> 409
        r = client.post(f"/api/sessions/{sid}/shared-files",
                        files={"file": ("a.txt", b"hello", "text/plain")})
        assert r.status_code == 409
        r = client.post("/api/attachments", params={"session_id": sid},
                        files={"file": ("x.png", b"not-a-png", "image/png")})
        assert r.status_code == 409
        r = client.post("/api/attachments", data={"session_id": sid},
                        files={"file": ("x.png", b"not-a-png", "image/png")})
        assert r.status_code == 409
        r = client.post("/api/files", params={"session_id": sid},
                        files={"file": ("a.txt", b"x", "text/plain")})
        assert r.status_code == 409
        r = client.post("/api/files", data={"session_id": sid},
                        files={"file": ("a.txt", b"x", "text/plain")})
        assert r.status_code == 409

        # compact -> 400 (and the TaskManager fallback fails the compact turn)
        r = client.post(f"/api/sessions/{sid}/compact", json={})
        assert r.status_code == 400
        tid = client.portal.call(client.state.tasks.compact, sid, "summarize")
        task = wait_task(client, tid)
        assert task["status"] == "failed" and "压缩" in (task["error"] or "")

        # team: delivered member remote + files -> 400; local delivered member -> allowed
        team = client.post("/api/sessions", json={"cwd": str(client.layout["proj"]), "team": True})
        assert team.status_code == 200, team.text
        gid = team.json()["id"]
        members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
        by_agent = {m["agent"]: m for m in members}
        assert "rem" in by_agent and "loc" in by_agent
        assert by_agent["rem"]["source"] == "remote" and by_agent["rem"]["status"] == "ok"

        up = client.post(f"/api/sessions/{gid}/shared-files",
                         files={"file": ("team.txt", b"team data", "text/plain")})
        assert up.status_code == 200, up.text
        rel = up.json()["path"]
        r = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@rem please read", "shared_files": [rel]})
        assert r.status_code == 400
        r = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@rem read [文件 C:\\tmp\\x.txt]", "shared_files": [rel]})
        assert r.status_code == 400
        r = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@rem look", "attachments": ["nope"]})
        assert r.status_code == 400
        # plain text mention of the remote member is allowed and runs a remote turn
        r = client.post(f"/api/sessions/{gid}/messages", json={"text": "@rem hello group"})
        assert r.status_code == 200, r.text
        assert mock.send_seen.wait(5)
        wait_for(lambda: any(row["kind"] == "reply" and row["speaker"] == "rem"
                             for row in client.get(f"/api/sessions/{gid}/team-messages").json()["items"]))
        assert mock.messages[-1]["contextId"].startswith("s_")

        # local delivered member with shared files is allowed even with a remote in the team
        r = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "@loc please read", "shared_files": [rel]})
        assert r.status_code == 200, r.text
        local_task = wait_task(client, r.json()["task_id"])
        assert local_task["status"] == "succeeded" and local_task["result"] == "local answer"


def test_team_uploaded_filename_mention_cannot_bypass_remote_member_restriction(client):
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="rem2", url=base, protocol="1.0").status_code == 200
        write_agent(client.layout["proj"] / ".agents" / "agents", "loc2")
        team = client.post("/api/sessions", json={"cwd": str(client.layout["proj"]), "team": True})
        assert team.status_code == 200, team.text
        gid = team.json()["id"]
        up = client.post(f"/api/sessions/{gid}/shared-files",
                         files={"file": ("@rem2", b"data", "text/plain")})
        assert up.status_code == 200, up.text
        rel = up.json()["path"]
        # The "<uploaded_files>" line names @rem2; the delivered member is the remote
        # member, so shared files are refused (400) and nothing is sent to it.
        r = client.post(f"/api/sessions/{gid}/messages",
                        json={"text": "请看附件", "shared_files": [rel]})
        assert r.status_code == 400, r.text
        assert "远程" in r.json()["detail"]
        assert mock.sends == 0


def test_switch_remote_and_team_creation_keep_model_fields(client):
    model_id = client.state.db.one("SELECT id FROM models ORDER BY id LIMIT 1")["id"]
    with serve(MockRemote("1.0").build) as (base, _app):
        assert create_remote(client, name="rmod", url=base, protocol="1.0").status_code == 200
        # new session with a remote agent ignores model fields
        sess = client.post("/api/sessions", json={
            "cwd": str(client.layout["proj"]), "agent": "rmod", "model_id": model_id})
        assert sess.status_code == 200, sess.text
        assert sess.json()["model_id"] is None and sess.json()["auto_order"] is None
        sid = sess.json()["id"]

        # an existing session pinned to a model keeps it when switched to the remote agent
        plain = client.post("/api/sessions", json={
            "cwd": str(client.layout["proj"]), "model_id": model_id})
        assert plain.status_code == 200, plain.text
        sid2 = plain.json()["id"]
        assert plain.json()["model_id"] == model_id
        r = client.put(f"/api/sessions/{sid2}", json={"agent": "rmod"})
        assert r.status_code == 200, r.text
        row = client.state.db.get_session(sid2)
        assert row["agent"] == "rmod" and row["model_id"] == model_id and row["auto_order"] is None
        detail = client.get(f"/api/sessions/{sid2}").json()
        assert detail["agent_info"]["source"] == "remote" and detail["agent_info"]["status"] == "ok"

        # model fields in the same PUT are ignored while selecting a remote agent
        r = client.put(f"/api/sessions/{sid2}", json={"agent": "rmod", "model_id": model_id + 100})
        assert r.status_code == 200
        assert client.state.db.get_session(sid2)["model_id"] == model_id

        # switching back to the main agent keeps the model picker usable
        r = client.put(f"/api/sessions/{sid2}", json={"agent": ""})
        assert r.status_code == 200
        assert client.state.db.get_session(sid2)["model_id"] == model_id
        r = client.post(f"/api/sessions/{sid2}/messages", json={"text": "local now"})
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "succeeded" and task["result"] == "local answer"

        # team creation includes the remote member without applying any model to it
        team = client.post("/api/sessions", json={"cwd": str(client.layout["proj"]), "team": True})
        assert team.status_code == 200, team.text
        members = client.get(f"/api/sessions/{team.json()['id']}/team-members").json()["items"]
        remote_member = next(m for m in members if m["agent"] == "rmod")
        member_row = client.state.db.get_session(remote_member["session_id"])
        assert member_row["model_id"] is None and member_row["auto_order"] is None


def test_remote_agent_leaves_assistant_and_integration_model_fields_alone(client):
    mid = client.state.db.one("SELECT id FROM models ORDER BY id LIMIT 1")["id"]
    assert create_remote(client, name="rmodelkeep", url="http://127.0.0.1:9/rmodelkeep",
                         protocol="1.0").status_code == 200
    s = client.state
    sid = s.assistant.ensure_session()
    s.db.update_session(sid, model_id=mid, auto_order=None)
    r = client.put("/api/assistant", json={"assistant_agent": "rmodelkeep"})
    assert r.status_code == 200, r.text
    row = s.db.get_session(sid)
    assert row["agent"] == "rmodelkeep" and row["model_id"] == mid and row["auto_order"] is None
    # A brand-new resident session created while a remote agent is selected gets no
    # model fields applied either.
    s.db.delete_setting("assistant_session_id")
    sid_new = s.assistant.ensure_session()
    new_row = s.db.get_session(sid_new)
    assert new_row["agent"] == "rmodelkeep"
    assert new_row["model_id"] is None and new_row["auto_order"] is None
    s.db.insert_session("s_int", str(client.layout["proj"]), "chat", "接入",
                        caller="integration:dingtalk")
    s.db.update_session("s_int", ext_source="dingtalk", model_id=mid, auto_order=None)
    r = client.put("/api/settings", json={"integration_agent": "rmodelkeep"})
    assert r.status_code == 200, r.text
    row = s.db.get_session("s_int")
    assert row["agent"] == "rmodelkeep" and row["model_id"] == mid and row["auto_order"] is None


def test_remote_session_info_short_circuits_prompt_composition(client):
    assert create_remote(client, name="rdesc", url="http://127.0.0.1:9/rdesc",
                         protocol="1.0").status_code == 200
    sess = new_remote_session(client, "rdesc")
    info = client.get(f"/api/sessions/{sess['id']}/info").json()
    assert info["remote"] is True
    assert info["system_prompt"] == "" and info["tools"] == []
    assert info["agent"]["brief"]["source"] == "remote" and info["agent"]["config"] is None


def test_remote_agents_name_unique_nocase_at_db_level(client):
    import sqlite3
    db = client.state.db
    idx = db.one("SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'remote_agents_name_nocase'")
    assert idx is not None
    db.create_remote_agent("DupCase", "http://127.0.0.1:9", "1.0")
    with pytest.raises(sqlite3.IntegrityError):
        db.create_remote_agent("dupcase", "http://127.0.0.1:9", "1.0")


def test_agents_module_recognizes_remote_agents(client):
    assert create_remote(client, name="rhelp", url="http://127.0.0.1:9/rhelp",
                         display_name="Remote Help", token="hidden").status_code == 200
    proj = str(client.layout["proj"])
    db = client.state.db
    assert agents.check_selection("rhelp", proj, db=db) == "rhelp"
    assert agents.check_selection("rhelp", proj, db) == "rhelp"
    assert agents.display_name(proj, "rhelp", db=db) == "Remote Help"
    assert agents.display_name(proj, "rhelp", db) == "Remote Help"
    with pytest.raises(agents.AgentError):
        agents.check_selection("rhelp", proj)  # old signature keeps file-only resolution
    avail = agents.available(proj, db=db)
    item = next(a for a in avail if a["name"] == "rhelp")
    assert item["source"] == "remote" and item["ok"] is True
    assert item["remote"]["url"] == "http://127.0.0.1:9/rhelp"
    assert "token" not in item and "hidden" not in json.dumps(item)
    # a project YAML of the same name shadows the remote (only the live one is offered)
    write_agent(client.layout["proj"] / ".agents" / "agents", "rhelp")
    avail2 = agents.available(proj, db=db)
    live = [a for a in avail2 if a["name"] == "rhelp"]
    assert len(live) == 1 and live[0]["source"] == "project"
    assert agents.display_name(proj, "rhelp", db=db) == "rhelp"


def test_remote_session_accepts_session_timeout_and_deleted_remote_fails(client):
    mock = MockRemote("1.0")
    mock.mode = "hang"
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="rtimeout", url=base, protocol="1.0").status_code == 200
        r = client.post("/api/sessions", json={
            "cwd": str(client.layout["proj"]), "agent": "rtimeout", "timeout_s": 0.25})
        assert r.status_code == 200, r.text
        sid = r.json()["id"]
        r = client.post(f"/api/sessions/{sid}/messages", json={"text": "wait"})
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "over_limit", task
        assert mock.cancel_seen.wait(3)

        # deleting the remote record leaves sessions pointing at a missing agent
        assert client.delete("/api/agents/remote/rtimeout").json() == {"ok": True}
        detail = client.get(f"/api/sessions/{sid}").json()
        assert detail["agent_info"]["status"] == "missing"
        r = client.post(f"/api/sessions/{sid}/messages", json={"text": "after delete"})
        task = wait_task(client, r.json()["task_id"])
        assert task["status"] == "failed" and "找不到 agent" in (task["error"] or "")


def test_integration_and_assistant_settings_accept_remote(client):
    with serve(MockRemote("1.0").build) as (base, _app):
        assert create_remote(client, name="rset", url=base, protocol="1.0").status_code == 200
        r = client.put("/api/settings", json={"integration_agent": "rset"})
        assert r.status_code == 200, r.text
        assert client.state.db.get_setting("integration_agent") == "rset"
        r = client.put("/api/assistant", json={"assistant_agent": "rset"})
        assert r.status_code == 200, r.text
        assert client.state.db.get_setting("assistant_agent") == "rset"
        # keeping the deleted/unknown name still 400s
        r = client.put("/api/settings", json={"integration_agent": "ghost"})
        assert r.status_code == 400


# -- R7 / R8 ---------------------------------------------------------------------

def test_a2a_catalog_and_task_agent_do_not_include_remote_agents(client):
    mock = MockRemote("1.0")
    with serve(mock.build) as (base, _app):
        assert create_remote(client, name="helper", url=base, protocol="1.0").status_code == 200
        catalog = client.get("/api/a2a/agents").json()
        assert all(row["name"] != "helper" for row in catalog)
        assert all(row["name"] != "helper" for row in a2a.published_agents(client.state))
        out = client.get("/a2a/agents")
        # api access is off by default -> 404; after enabling it, the directory still lacks the remote
        assert out.status_code == 404
        tok = client.state.db.create_token("api", api=True)["token"]
        out = client.get("/a2a/agents", headers={"Authorization": f"Bearer {tok}"})
        assert out.status_code == 200 and all(row["name"] != "helper" for row in out.json())

        # an AgentTask still uses the General agent only
        r = client.post("/api/tasks", json={"instruction": "general task",
                                            "cwd": str(client.layout["proj"])})
        assert r.status_code == 200, r.text
        task = wait_task(client, r.json()["id"])
        assert task["status"] == "succeeded" and task["result"] == "local answer"
        assert mock.sends == 0
        assert task["agent"] == ""


def test_computer_backends_never_declare_a2a(client):
    backends = client.get("/api/computer-backends").json()["backends"]
    assert backends and all("a2a" not in str(b).lower() for b in backends)
    token = client.state.db.create_token("pc", computer=True)["token"]
    hello = client.get("/api/computer/hello", headers={"Authorization": f"Bearer {token}"})
    assert hello.status_code == 200, hello.text
    assert all("a2a" not in str(b).lower() for b in hello.json()["backends"])
