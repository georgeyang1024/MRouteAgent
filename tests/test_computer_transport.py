"""Computer access control and the /api/computer/* protocol (AC4, AC5, AC10/12)."""

from __future__ import annotations

import hashlib
import json
import time

import httpx
import pytest

from computer_fixtures import isolate_dirs, live_server, make_state, wait_for
from conftest import sse
from mrouteagent import computers


def _panel_headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_computer_token_rules_and_gate(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    state.db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('p2', 'http://x/v1', 'k') "
                     "ON CONFLICT DO NOTHING")
    work = tmp_path / "work"
    work.mkdir()
    admin_token = state.db.new_default_token
    with live_server(state) as base:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as h:
            # 2026-12-31 (ADR 0144/0146 revision): `computer` is a legacy alias of `api`;
            # the API-only token (no panel) still calls the computer transport
            r = h.post("/api/tokens", json={"name": "pc", "computer": True, "panel": False},
                       headers=_panel_headers(admin_token))
            assert r.status_code == 200, r.text
            pc = r.json()["token"]
            assert r.json()["api"] is True and "computer" not in r.json()
            listed = h.get("/api/tokens", headers=_panel_headers(admin_token)).json()
            assert any(t["name"] == "pc" and t["api"] and "computer" not in t for t in listed)
            # gate: no token / admin without API access / Origin / API-only
            r = h.get("/api/computer/hello")
            assert r.status_code == 401 and r.json()["code"] == "unauthorized"
            r = h.get("/api/computer/hello", headers=_panel_headers(admin_token))
            assert r.status_code == 403 and r.json()["code"] == "forbidden"
            r = h.get("/api/computer/hello", headers=_panel_headers(pc))
            assert r.status_code == 200 and r.json()["backends"] == ["mrouteagent"]
            r = h.get("/api/computer/hello", headers={**_panel_headers(pc), "Origin": "http://evil.example"})
            assert r.status_code == 403 and r.json()["code"] == "forbidden"
            # an API-only token cannot use panel writes, auth check or the terminal,
            # but the API entries (integrations, webhook, A2A, computer) are open to it
            assert h.post("/api/sessions", json={"cwd": str(work)}, headers=_panel_headers(pc)).status_code == 403
            assert h.put("/api/settings", json={"max_concurrency": 2}, headers=_panel_headers(pc)).status_code == 403
            assert h.post("/api/auth/check", headers=_panel_headers(pc)).status_code == 403
            assert h.post("/api/assistants/webhook", json={}, headers=_panel_headers(pc)).status_code != 403
            # a plain token without API access is refused on the transport
            r = h.post("/api/tokens", json={"name": "plain"}, headers=_panel_headers(admin_token))
            plain = r.json()
            assert h.get("/api/computer/hello", headers=_panel_headers(plain["token"])).status_code == 403
            # legacy `computer: true` on an update folds into `api` (panel untouched)
            r = h.put(f"/api/tokens/{plain['id']}", json={"computer": True}, headers=_panel_headers(admin_token))
            assert r.status_code == 200 and r.json()["token"]["api"] is True and "computer" not in r.json()["token"]
            assert r.json()["token"]["panel"] is True
            assert h.get("/api/computer/hello", headers=_panel_headers(plain["token"])).status_code == 200
            assert h.post("/api/sessions", json={"cwd": str(work)},
                          headers=_panel_headers(plain["token"])).status_code == 200
            # turning API access off takes the transport away again
            r = h.put(f"/api/tokens/{plain['id']}", json={"computer": False}, headers=_panel_headers(admin_token))
            assert r.status_code == 200 and r.json()["token"]["api"] is False
            assert h.get("/api/computer/hello", headers=_panel_headers(plain["token"])).status_code == 403
            # admin + computer token still behaves like a normal token and calls the transport
            r = h.post("/api/tokens", json={"name": "adm-pc", "admin": True, "computer": True},
                       headers=_panel_headers(admin_token))
            both = r.json()["token"]
            assert h.post("/api/sessions", json={"cwd": str(work)}, headers=_panel_headers(both)).status_code == 200
            assert h.get("/api/computer/hello", headers=_panel_headers(both)).status_code == 200
            # open panel reads without a token stay open (ADR 0044)
            assert h.get("/api/sessions").status_code == 200
        # later requests no longer work after the token is deleted
    state.db.close()


def _payload(instance, *, key="rcpt_direct1", instruction="say hi", hop=0, visited=None, backend="mrouteagent"):
    return {
        "idempotency_key": key,
        "origin_instance_id": instance,
        "origin_task_id": key,
        "origin_session_id": "",
        "mode": "task",
        "backend": backend,
        "workdir": "",
        "instruction": instruction,
        "context": [],
        "extra_system": "",
        "agent": {
            "name": "worker", "display_name": "worker", "prompt": "", "switches": {},
            "model": {"auto": "low"}, "tools_allow": [], "tools_deny": [],
            "skills": None, "mcp": None, "max_steps": 5, "timeout_s": 10,
            "compaction_threshold": 0.85,
        },
        "inputs": [],
        "deadline_s": 10,
        "computer_hop": hop,
        "visited": visited or [],
    }


def test_protocol_submit_idempotency_loop_hidden_and_release(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path, scripts={"m": [sse("remote answer")]})
    token = state.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "remote-work"
    local_instance = "a" * 32
    with live_server(state) as base:
        with httpx.Client(base_url=base, timeout=15, trust_env=False) as h:
            hdr = _panel_headers(token)
            # hello / probe
            hello = h.get("/api/computer/hello", headers=hdr).json()
            assert hello["backends"] == ["mrouteagent"] and hello["instance_id"]
            r = h.post("/api/computer/probe", json={"workdir": str(workdir)}, headers=hdr)
            assert r.status_code == 200 and r.json()["ok"] is True
            assert h.get("/api/computer/hello", headers={**hdr, "Origin": "http://x"}).status_code == 403
            # self / loop / incompatible rejections
            body = {**_payload(local_instance), "workdir": str(workdir)}
            r = h.post("/api/computer/tasks", json={**body, "origin_instance_id": hello["instance_id"]}, headers=hdr)
            assert r.status_code == 403 and r.json()["code"] == "self"
            r = h.post("/api/computer/tasks", json={**body, "visited": [hello["instance_id"]]}, headers=hdr)
            assert r.status_code == 403 and r.json()["code"] == "loop"
            r = h.post("/api/computer/tasks", json={**body, "computer_hop": 4}, headers=hdr)
            assert r.status_code == 403 and r.json()["code"] == "loop"
            r = h.post("/api/computer/tasks", json={**body, "backend": "codex"}, headers=hdr)
            assert r.status_code == 400 and r.json()["code"] == "incompatible"
            # submit, idempotent replay, conflict
            r = h.post("/api/computer/tasks", json=body, headers=hdr)
            assert r.status_code == 200, r.text
            rid = r.json()["remote_task_id"]
            assert r.json()["status"] == "queued"
            r2 = h.post("/api/computer/tasks", json=body, headers=hdr)
            assert r2.status_code == 200 and r2.json()["remote_task_id"] == rid
            r3 = h.post("/api/computer/tasks", json={**body, "instruction": "changed"}, headers=hdr)
            assert r3.status_code == 409 and r3.json()["code"] == "conflict"
            # poll to success
            end = time.time() + 10
            while time.time() < end:
                st = h.get(f"/api/computer/tasks/{rid}", headers=hdr).json()
                if st["status"] in ("succeeded", "failed", "cancelled", "over_limit"):
                    break
                time.sleep(0.05)
            assert st["status"] == "succeeded", st
            assert st["result"] == "remote answer"
            assert st["stats"]["rounds"] >= 1 and st["outputs"] == []
            # hidden session is absent from sessions list; task is visible in tasks list
            sessions = h.get("/api/sessions").json()["items"]
            hidden = state.db.one("SELECT id FROM sessions WHERE source = 'computer'")
            assert hidden and all(s["id"] != hidden["id"] for s in sessions)
            tasks = h.get("/api/tasks").json()["items"]
            row = next(t for t in tasks if t["id"] == rid)
            assert row["computer_remote"] is True
            assert row["computer"]["origin_instance_id"] == local_instance
            assert state.db.get_task(rid)["agent"] == ""
            # release is idempotent
            assert h.post(f"/api/computer/tasks/{rid}/release", headers=hdr).status_code == 200
            assert h.post(f"/api/computer/tasks/{rid}/release", headers=hdr).status_code == 200
            # queued task waiting for inputs can be cancelled; cancel is idempotent
            pending = {**body, "idempotency_key": "rcpt_pending", "origin_task_id": "rcpt_pending",
                       "inputs": [{"name": "a.txt", "size": 1, "sha256": "0" * 64}]}
            rid2 = h.post("/api/computer/tasks", json=pending, headers=hdr).json()["remote_task_id"]
            r = h.post(f"/api/computer/tasks/{rid2}/cancel", headers=hdr)
            assert r.status_code == 200 and r.json()["status"] == "cancelled"
            r = h.post(f"/api/computer/tasks/{rid2}/cancel", headers=hdr)
            assert r.status_code == 200 and r.json()["status"] == "cancelled"
            assert h.post("/api/computer/tasks/rcpt_missing/cancel", headers=hdr).status_code == 404
    state.db.close()


def test_request_body_and_input_upload_limits(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    remote = make_state(tmp_path)
    token = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "work"
    instance = "c" * 32
    payload = _payload(instance, key="rcpt_limits")
    payload["workdir"] = str(workdir)
    payload["inputs"] = [{"name": "a.txt", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}]
    with live_server(remote) as base:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as h:
            hdr = _panel_headers(token)
            # JSON body over the (test-shrunk) limit is refused before parsing
            from mrouteagent import computer_transport
            monkeypatch.setattr(computer_transport, "MAX_JSON_BYTES", 16)
            r = h.post("/api/computer/tasks", json=payload, headers=hdr)
            assert r.status_code == 413 and r.json()["code"] == "too_large"
            monkeypatch.undo()
            # a real submit, then shrink the upload limit: chunked/large body refused
            rid = h.post("/api/computer/tasks", json=payload, headers=hdr).json()["remote_task_id"]
            monkeypatch.setattr(computer_transport, "MAX_INPUT_BYTES", 2)
            r = h.put(f"/api/computer/tasks/{rid}/inputs/a.txt", content=b"abc",
                      headers={**hdr, "X-Content-Sha256": hashlib.sha256(b"abc").hexdigest()})
            assert r.status_code == 413 and r.json()["code"] == "too_large"
            monkeypatch.undo()
            h.post(f"/api/computer/tasks/{rid}/cancel", headers=hdr)
    remote.db.close()


def test_self_dispatch_allowed_for_cli_backend(tmp_path, monkeypatch):
    from computer_fixtures import isolate_dirs, wait_task
    from starlette.testclient import TestClient
    from mrouteagent import computer_backends
    from mrouteagent.app import create_app

    isolate_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(computer_backends, "detected_backends", lambda: ["pi"])
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi")
    seen = []

    async def fake_run(spec, registry):
        seen.append({"backend": spec.backend, "model": spec.model})
        return computer_backends.BackendResult(
            True, result="pi self answer",
            stats={"rounds": 1, "tool_calls": 0, "prompt_tokens": 1, "completion_tokens": 1})

    monkeypatch.setattr(computer_backends, "run", fake_run)
    state = make_state(tmp_path)
    token = state.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "work"
    proj = tmp_path / "proj"
    proj.mkdir()
    with live_server(state) as base:
        # protocol level first: the same node may submit a CLI backend to
        # itself only with itself as the sole visited origin
        with httpx.Client(base_url=base, timeout=15, trust_env=False) as h:
            hdr = _panel_headers(token)
            hello = h.get("/api/computer/hello", headers=hdr).json()
            local = hello["instance_id"]
            assert hello["backends"] == ["mrouteagent", "pi"]
            own = _payload(local, backend="pi", visited=[local], key="rcpt_self1")
            r = h.post("/api/computer/tasks", json={**own, "workdir": str(workdir)}, headers=hdr)
            assert r.status_code == 200, r.text
            r = h.post("/api/computer/tasks", json={
                **_payload(local, backend="pi", visited=[local, "other"], key="rcpt_self2"),
                "workdir": str(workdir)}, headers=hdr)
            assert r.status_code == 403 and r.json()["code"] == "loop"
            r = h.post("/api/computer/tasks", json={
                **_payload(local, backend="mrouteagent", visited=[local], key="rcpt_self3"),
                "workdir": str(workdir)}, headers=hdr)
            assert r.status_code == 403 and r.json()["code"] == "self"
        seen.clear()
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers", json={
                "id": "local-pi", "name": "本机 Pi", "backend": "pi", "url": base,
                "token": token, "workdir": str(workdir), "model": "opencode-go/glm-5.3-flash"})
            assert r.status_code == 200, r.text
            out = c.post("/api/computers/local-pi/test").json()
            assert out["ok"] is True and out["code"] == "ok", out
            r = c.post("/api/tasks", json={"instruction": "hi", "cwd": str(proj),
                                           "computer": "local-pi"})
            assert r.status_code == 200, r.text
            task = wait_task(c, r.json()["id"])
            assert task["status"] == "succeeded", task
            assert task["result"] == "pi self answer"
            assert task["computer"]["id"] == "local-pi"
            assert seen == [{"backend": "pi", "model": "opencode-go/glm-5.3-flash"}], seen
    state.db.close()
