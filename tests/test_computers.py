"""Computers registry, test connection and data migration (AC1–AC3, AC6 API)."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from computer_fixtures import isolate_dirs, live_server, make_state, write_agent
from conftest import add_model, sse
from mrouteagent.app import State, create_app
from mrouteagent.db import Database


def test_migration_adds_computer_table_and_column(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                 "token TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL, "
                 "created_at REAL NOT NULL, last_used_at REAL, external INTEGER NOT NULL DEFAULT 0)")
    from mrouteagent.auth import hash_token
    conn.execute("INSERT INTO tokens(name, token, token_hash, prefix, created_at, external) "
                 "VALUES('old', 'nat_old', ?, 'nat_old', 0, 0)", (hash_token("nat_old"),))
    conn.commit()
    conn.close()
    db = Database(path)
    cols = [r["name"] for r in db.all("PRAGMA table_info(tokens)")]
    assert "computer" in cols
    assert db.list_tokens()[0]["computer"] == 0
    assert db.one("SELECT name FROM sqlite_master WHERE type='table' AND name='computers'")
    from mrouteagent import computers
    first = computers.instance_id(db)
    assert first and len(first) == 32
    db.close()
    again = Database(path)
    assert computers.instance_id(again) == first
    again.close()
    other = Database(tmp_path / "other.db")
    assert computers.instance_id(other) != first
    other.close()


def test_crud_mask_validation_and_bound_agents(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=admin) as c:
        body = {"id": "office-pc", "name": "办公室主机", "url": "HTTP://Example.COM:80/",
                "token": "nat_secret_token_value_123456", "workdir": "/data/work/"}
        r = c.post("/api/computers", json=body)
        assert r.status_code == 200, r.text
        item = r.json()
        assert item["url"] == "http://example.com"
        assert item["workdir"] == "/data/work"
        assert item["token_set"] is True and "token" not in item
        assert "•" in item["token_mask"] and item["token_mask"] != body["token"]
        listed = c.get("/api/computers").json()["items"]
        assert len(listed) == 1 and "token" not in listed[0]
        # Duplicate id / normalized url are conflicts; invalid fields are 400.
        assert c.post("/api/computers", json={**body, "url": "http://other"}).status_code == 409
        assert c.post("/api/computers", json={**body, "id": "other"}).status_code == 409
        assert c.post("/api/computers", json={**body, "id": "local"}).status_code == 400
        assert c.post("/api/computers", json={**body, "id": "Bad"}).status_code == 400
        assert c.post("/api/computers", json={**body, "id": "x2", "url": "ftp://a"}).status_code == 400
        assert c.post("/api/computers", json={**body, "id": "x3", "workdir": "rel/path"}).status_code == 400
        assert c.post("/api/computers", json={**body, "id": "x4", "backend": "unknown"}).status_code == 400
        assert c.post("/api/computers", json={**body, "id": "x5", "url": "http://pi-node",
                                               "backend": "pi"}).status_code == 200
        # Update: empty/masked token keeps the stored one; new token replaces it.
        r = c.put("/api/computers/office-pc", json={"name": "改名", "token": ""})
        assert r.status_code == 200 and r.json()["name"] == "改名"
        assert state.db.get_computer("office-pc")["token"] == body["token"]
        r = c.put("/api/computers/office-pc", json={"token": item["token_mask"]})
        assert state.db.get_computer("office-pc")["token"] == body["token"]
        r = c.put("/api/computers/office-pc", json={"token": "nat_new_token_value_987654"})
        assert state.db.get_computer("office-pc")["token"] == "nat_new_token_value_987654"
        # Disabled shows as disabled.
        r = c.put("/api/computers/office-pc", json={"enabled": False})
        assert r.json()["status"] == "disabled"
        # bound_agents sees system/project/session agents.
        agents_dir = Path(state.db.path).parent / "sysagents"
        monkeypatch.setattr("mrouteagent.agents.SYSTEM_AGENTS_ROOT", str(agents_dir))
        write_agent(agents_dir, "worker", "description: w\ncomputer: office-pc\n")
        listed = c.get("/api/computers").json()["items"]
        assert {"name": "worker", "display_name": "worker"} in listed[0]["bound_agents"]
        # Delete.
        assert c.delete("/api/computers/x5").status_code == 200
        assert c.delete("/api/computers/office-pc").status_code == 200
        assert c.get("/api/computers").json()["items"] == []
        assert c.delete("/api/computers/office-pc").status_code == 404
    state.db.close()


def test_test_connection_matrix_with_real_remote(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    remote = make_state(tmp_path / "remote", name="data.db") if False else None
    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    no_computer_token = remote.db.create_token("plain")["token"]
    workdir = tmp_path / "remote-work"
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            # unsaved test does not persist anything
            r = c.post("/api/computers/test", json={"url": base, "token": rtoken,
                                                    "workdir": str(workdir)})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["ok"] is True and out["code"] == "ok"
            assert out["version"] and out["instance_id"] and out["backends"] == ["mrouteagent"]
            assert out["latency_ms"] is not None
            assert c.get("/api/computers").json()["items"] == []
            # save and persisted test writes status fields
            c.post("/api/computers", json={"id": "pc", "name": "远程", "url": base,
                                           "token": rtoken, "workdir": str(workdir)})
            r = c.post("/api/computers/pc/test")
            assert r.status_code == 200 and r.json()["ok"] is True
            item = c.get("/api/computers").json()["items"][0]
            assert item["status"] == "online" and item["latency_ms"] is not None
            assert item["remote_version"] and item["instance_id"] and item["remote_backends"] == ["mrouteagent"]
            assert item["last_checked_at"]
            # wrong token -> unauthorized
            c.put("/api/computers/pc", json={"token": "nat_wrong_token_value_000000"})
            r = c.post("/api/computers/pc/test").json()
            assert r["ok"] is False and r["code"] == "unauthorized"
            assert c.get("/api/computers").json()["items"][0]["status"] == "unauthorized"
            # token without computer bit -> forbidden, saved status unauthorized + mentions permission
            c.put("/api/computers/pc", json={"token": no_computer_token})
            r = c.post("/api/computers/pc/test").json()
            assert r["ok"] is False and r["code"] == "forbidden"
            item = c.get("/api/computers").json()["items"][0]
            assert item["status"] == "unauthorized" and "权限" in item["status_error"]
            # unreachable -> offline
            c.put("/api/computers/pc", json={"token": rtoken, "url": "http://127.0.0.1:1"})
            r = c.post("/api/computers/pc/test").json()
            assert r["ok"] is False and r["code"] in ("unreachable", "timeout")
            assert c.get("/api/computers").json()["items"][0]["status"] == "offline"
            # workdir not writable (parent is a file) -> workdir / status error
            blocker = tmp_path / "blocker"
            blocker.write_text("x", encoding="utf-8")
            c.put("/api/computers/pc", json={"url": base, "workdir": str(blocker / "sub")})
            r = c.post("/api/computers/pc/test").json()
            assert r["ok"] is False and r["code"] == "workdir"
            assert c.get("/api/computers").json()["items"][0]["status"] == "error"
            # malformed request -> 400
            assert c.post("/api/computers/test", json={"url": "ftp://x", "token": "t",
                                                       "workdir": "/tmp"}).status_code == 400
        state.db.close()
    remote.db.close()


def test_self_detection(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    token = state.db.create_token("pc", computer=True)["token"]
    with live_server(state) as base:
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            c.post("/api/computers", json={"id": "me", "name": "本机", "url": base,
                                           "token": token, "workdir": str(tmp_path / "w")})
            r = c.post("/api/computers/me/test").json()
            assert r["ok"] is False and r["code"] == "self"
            assert c.get("/api/computers").json()["items"][0]["status"] == "unknown"
            # unsaved test also says self
            r = c.post("/api/computers/test", json={"url": base, "token": token,
                                                    "workdir": str(tmp_path / "w")})
            assert r.status_code == 200 and r.json()["code"] == "self"
    state.db.close()


def test_public_http_warning(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    from mrouteagent import computers
    assert computers.is_public_http("http://example.com:8080") is True
    assert computers.is_public_http("http://127.0.0.1:8080") is False
    assert computers.is_public_http("https://example.com") is False


def test_non_mrouteagent_server_is_incompatible(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    app = Starlette()  # every route is 404: no /api/computer/hello here
    with live_server(state, app=app) as base:
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers/test", json={"url": base, "token": "nat_x",
                                                    "workdir": str(tmp_path / "w")})
            assert r.status_code == 200
            out = r.json()
            assert out["ok"] is False and out["code"] == "incompatible"
    state.db.close()


def test_root_workdir_is_rejected(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    from mrouteagent import computers
    for bad in ("/", "C:\\", "C:/"):
        try:
            computers.normalize_workdir(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"root workdir accepted: {bad!r}")
    state = make_state(tmp_path)
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=admin) as c:
        r = c.post("/api/computers", json={"id": "root", "name": "r", "url": "http://127.0.0.1:9",
                                           "token": "t", "workdir": "/"})
        assert r.status_code == 400
    state.db.close()


def test_self_connection_allowed_for_cli_backend_only(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    from mrouteagent import computer_backends
    monkeypatch.setattr(computer_backends, "detected_backends", lambda: ["pi"])
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi")
    state = make_state(tmp_path)
    token = state.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "w"
    with live_server(state) as base:
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers", json={"id": "me-pi", "name": "本机 Pi", "backend": "pi",
                                               "url": base, "token": token, "workdir": str(workdir)})
            assert r.status_code == 200, r.text
            out = c.post("/api/computers/me-pi/test").json()
            assert out["ok"] is True and out["code"] == "ok", out
            assert out["backends"] == ["mrouteagent", "pi"]
            # the same address with the mrouteagent backend still points at itself
            r = c.post("/api/computers", json={"id": "me-mra", "name": "本机", "url": base,
                                               "token": token, "workdir": str(workdir)})
            assert r.status_code == 200, r.text
            out = c.post("/api/computers/me-mra/test").json()
            assert out["ok"] is False and out["code"] == "self"
    state.db.close()


def test_model_field_and_url_backend_uniqueness(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    body = {"id": "a", "name": "A", "url": "http://host:1", "token": "nat_secret_token_value_123456",
            "workdir": "/work", "backend": "pi", "model": "opencode-go/glm-5.3-flash"}
    with TestClient(create_app(state), headers=admin) as c:
        r = c.post("/api/computers", json=body)
        assert r.status_code == 200 and r.json()["model"] == "opencode-go/glm-5.3-flash"
        # duplicate url + same backend conflicts; same url with another backend is allowed
        assert c.post("/api/computers", json={**body, "id": "b"}).status_code == 409
        r = c.post("/api/computers", json={**body, "id": "c", "backend": "dsh", "model": ""})
        assert r.status_code == 200 and r.json()["model"] == ""
        assert c.put("/api/computers/c", json={"backend": "pi"}).status_code == 409
        # model can be updated and cleared; whitespace is rejected
        assert c.put("/api/computers/a", json={"model": "opencode-go/hy4-flash"}).json()["model"] == "opencode-go/hy4-flash"
        assert c.put("/api/computers/a", json={"model": ""}).json()["model"] == ""
        assert c.put("/api/computers/a", json={"model": "bad model"}).status_code == 400
        listed = {i["id"]: i for i in c.get("/api/computers").json()["items"]}
        assert "model" in listed["a"] and "model" in listed["c"]
    state.db.close()


def test_models_endpoint_controller_and_node(tmp_path, monkeypatch):
    import httpx
    isolate_dirs(monkeypatch, tmp_path)
    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    with live_server(remote) as base:
        with httpx.Client(base_url=base, timeout=15, trust_env=False) as h:
            hdr = {"Authorization": f"Bearer {rtoken}"}
            r = h.get("/api/computer/models?backend=mrouteagent", headers=hdr)
            assert r.status_code == 200 and r.json()["models"] == ["fake/m"], r.text
            r = h.get("/api/computer/models?backend=pi", headers=hdr)
            assert r.status_code == 400 and r.json()["code"] == "incompatible"
            assert h.get("/api/computer/models?backend=mrouteagent").status_code == 401
        state = make_state(tmp_path / "local")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers/models", json={"url": base, "token": rtoken,
                                                      "backend": "mrouteagent"})
            out = r.json()
            assert r.status_code == 200 and out["ok"] is True and out["models"] == ["fake/m"], out
            # a saved computer supplies its stored token when the form leaves it blank
            c.post("/api/computers", json={"id": "pc", "name": "PC", "url": base,
                                           "token": rtoken, "workdir": str(tmp_path / "w")})
            out = c.post("/api/computers/models", json={"id": "pc", "url": base, "token": "",
                                                        "backend": "mrouteagent"}).json()
            assert out["ok"] is True and out["models"] == ["fake/m"]
            out = c.post("/api/computers/models", json={"url": base, "token": rtoken,
                                                        "backend": "pi"}).json()
            assert out["ok"] is False and out["code"] == "incompatible"
        state.db.close()
    remote.db.close()


def test_probe_endpoint_lists_remote_backends(tmp_path, monkeypatch):
    """POST /computers/probe: hello-only, the form fetches the remote's backends (ADR 0136)."""
    isolate_dirs(monkeypatch, tmp_path)
    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers/probe", json={"url": base, "token": rtoken})
            out = r.json()
            assert r.status_code == 200 and out["ok"] is True, out
            assert "mrouteagent" in out["backends"], out
            # a saved computer supplies its stored token when the form leaves it blank
            c.post("/api/computers", json={"id": "pc", "name": "PC", "url": base,
                                           "token": rtoken, "workdir": str(tmp_path / "w")})
            out = c.post("/api/computers/probe", json={"id": "pc", "url": base, "token": ""}).json()
            assert out["ok"] is True and "mrouteagent" in out["backends"], out
            # a wrong token fails as unauthorized, and no token at all is a 400
            out = c.post("/api/computers/probe", json={"url": base, "token": "nat_wrong"}).json()
            assert out["ok"] is False and out["code"] == "unauthorized", out
            assert c.post("/api/computers/probe", json={"url": base, "token": ""}).status_code == 400
        state.db.close()
    remote.db.close()


def test_legacy_node_model_listing_falls_back_to_public_models(tmp_path, monkeypatch):
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    isolate_dirs(monkeypatch, tmp_path)

    async def hello(request):
        return JSONResponse({"name": "old-node", "version": "0.6.2",
                             "instance_id": "legacy-instance-id",
                             "backends": ["mrouteagent"],
                             "capabilities": ["tasks", "cancel", "files", "probe"]})

    async def models(request):
        assert "authorization" not in {k.lower() for k in request.headers}
        return JSONResponse([
            {"provider_name": "opencode-go", "model": "hy4", "enabled": True, "provider_enabled": True},
            {"provider_name": "opencode-go", "model": "old-off", "enabled": False, "provider_enabled": True},
            {"provider_name": "off-provider", "model": "x", "enabled": True, "provider_enabled": False},
        ])

    app = Starlette(routes=[Route("/api/computer/hello", hello), Route("/api/models", models)])
    state = make_state(tmp_path)
    token = state.db.create_token("pc", computer=True)["token"]
    with live_server(state, app=app) as base:
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            r = c.post("/api/computers/models", json={"url": base, "token": token,
                                                      "backend": "mrouteagent"})
            out = r.json()
            assert r.status_code == 200 and out["ok"] is True, out
            assert out["models"] == ["opencode-go/hy4"]
            # CLI backends never fall back to the mrouteagent model table
            out = c.post("/api/computers/models", json={"url": base, "token": token,
                                                        "backend": "pi"}).json()
            assert out["ok"] is False and out["code"] == "incompatible"
    state.db.close()


def test_self_target_records_need_no_url_or_token(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    from mrouteagent import computer_backends, computers

    monkeypatch.setattr(computer_backends, "detected_backends", lambda: ["pi"])
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi")

    async def fake_list(backend, db=None):
        return ["m/fake"]

    monkeypatch.setattr(computer_backends, "list_models", fake_list)
    state = make_state(tmp_path)
    workdir = tmp_path / "w"
    with live_server(state) as base:
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin, base_url=base) as c:
            # self target: the body carries no url or token
            r = c.post("/api/computers", json={"id": "local-pi", "name": "本机 Pi", "backend": "pi",
                                               "target": "self", "workdir": str(workdir)})
            assert r.status_code == 200, r.text
            item = r.json()
            assert item["target"] == "self" and item["url"] == base
            assert item["token_set"] is True
            self_token = computers.ensure_self_token(state.db)
            assert state.db.get_computer("local-pi")["token"] == self_token
            # test connection and model listing work with the managed self token
            out = c.post("/api/computers/local-pi/test").json()
            assert out["ok"] is True, out
            out = c.post("/api/computers/models", json={"backend": "pi", "target": "self"}).json()
            assert out["ok"] is True and out["models"] == ["m/fake"], out
            # unsaved form values also work in self mode
            out = c.post("/api/computers/test", json={"backend": "pi", "target": "self",
                                                      "workdir": str(workdir)}).json()
            assert out["ok"] is True, out
            out = c.post("/api/computers/models", json={"id": "local-pi", "backend": "pi",
                                                        "target": "self"}).json()
            assert out["ok"] is True and out["models"] == ["m/fake"], out
            # mrouteagent can never target this service
            r = c.post("/api/computers", json={"id": "bad", "name": "X", "backend": "mrouteagent",
                                               "target": "self", "workdir": str(workdir)})
            assert r.status_code == 400
            r = c.post("/api/computers/test", json={"backend": "mrouteagent", "target": "self",
                                                    "workdir": str(workdir)})
            assert r.status_code == 400
            # a remote record switched to self picks up the managed url + token
            r = c.post("/api/computers", json={"id": "r1", "name": "R", "backend": "dsh",
                                               "url": "http://h:1", "token": "nat_secret_token_value_123456",
                                               "workdir": str(workdir)})
            assert r.status_code == 200 and r.json()["target"] == "remote"
            r = c.put("/api/computers/r1", json={"target": "self"})
            assert r.status_code == 200, r.text
            assert r.json()["target"] == "self" and r.json()["url"] == base
            assert state.db.get_computer("r1")["token"] == self_token
    state.db.close()
