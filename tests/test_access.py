"""ADR 0144–0146: token api/panel migration, permission matrix, public_url verify."""

from __future__ import annotations

import json
import sqlite3
import time

import pytest
from starlette.testclient import TestClient

from mrouteagent import access
from mrouteagent.app import State, create_app
from mrouteagent.auth import computer_only, hash_token
from mrouteagent.db import Database


def _old_db(path, *, api_enabled=None, tokens=(), settings=None):
    """Build a pre-0144 database with the legacy token columns."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE tokens (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          token TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE,
          prefix TEXT NOT NULL, created_at REAL NOT NULL, last_used_at REAL,
          external INTEGER NOT NULL DEFAULT 0, admin INTEGER NOT NULL DEFAULT 0,
          terminal INTEGER NOT NULL DEFAULT 0, webhook INTEGER NOT NULL DEFAULT 0,
          computer INTEGER NOT NULL DEFAULT 0
        );
    """)
    if api_enabled is not None:
        conn.execute("INSERT INTO settings(key, value) VALUES('api_enabled', ?)", (json.dumps(api_enabled),))
    for key, value in (settings or {}).items():
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, json.dumps(value)))
    for row in tokens:
        value = "nat_" + row["name"]
        conn.execute(
            "INSERT INTO tokens(name, token, token_hash, prefix, created_at, external, admin, terminal, webhook, computer) "
            "VALUES(?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (row["name"], value, hash_token(value), value[:12],
             int(row.get("external", False)), int(row.get("admin", False)),
             int(row.get("terminal", False)), int(row.get("webhook", False)),
             int(row.get("computer", False))),
        )
    conn.commit()
    conn.close()


def test_migration_folds_old_bits_and_keeps_switch_off_closed(tmp_path):
    path = tmp_path / "old.db"
    _old_db(path, api_enabled=False, tokens=[
        {"name": "ext", "external": True},
        {"name": "hook", "webhook": True},
        {"name": "both", "external": True, "webhook": True},
        {"name": "admin", "admin": True, "terminal": True},
    ], settings={"a2a_cwd": "/old/a2a"})
    db = Database(path)
    by_name = {t["name"]: t for t in db.list_tokens()}
    # api = external OR webhook OR a2a, then cleared because old api_enabled was off
    assert all(t["api"] == 0 for t in by_name.values())
    assert all(t["panel"] == 1 for t in by_name.values())
    assert db.has_setting("api_switch_retired")
    assert db.get_setting("api_enabled") is False  # kept for downgrade only
    assert access.api_enabled(db) is False
    db.close()
    # second start: stamp present, no re-run
    db = Database(path)
    assert db.has_setting("api_switch_retired")
    assert access.api_enabled(db) is False
    db.close()


def test_migration_with_switch_on_and_idempotency(tmp_path):
    path = tmp_path / "old.db"
    _old_db(path, api_enabled=True, tokens=[
        {"name": "ext", "external": True},
        {"name": "hook", "webhook": True},
        {"name": "plain"},
    ])
    db = Database(path)
    by_name = {t["name"]: t for t in db.list_tokens()}
    assert by_name["ext"]["api"] == 1 and by_name["hook"]["api"] == 1 and by_name["plain"]["api"] == 0
    assert access.api_enabled(db) is True
    db.close()
    db = Database(path)
    assert {t["name"]: t["api"] for t in db.list_tokens()} == {"ext": 1, "hook": 1, "plain": 0}
    db.close()


def test_migration_keeps_legacy_computer_only_tokens_computer_only(tmp_path):
    """security-a2a-shared-files-design risk 1 + W5 HTTP-level assertions."""
    path = tmp_path / "old.db"
    _old_db(path, api_enabled=True, tokens=[
        {"name": "pc", "computer": True},
        {"name": "admin", "admin": True, "terminal": True},
    ])
    db = Database(path)
    pc = next(t for t in db.list_tokens() if t["name"] == "pc")
    assert pc["panel"] == 0 and computer_only(pc)
    assert db.get_setting("api_enabled") is True
    db.close()
    # W5: after migration the old computer-only token still works on /api/computer/*
    # and is refused by ComputerGate on every other /api write.
    state = State(path)
    headers = {"Authorization": "Bearer nat_pc"}
    with TestClient(create_app(state)) as c:
        hello = c.get("/api/computer/hello", headers=headers)
        assert hello.status_code == 200, hello.text
        for method, url, body in (
            ("post", "/api/sessions", {"cwd": str(tmp_path)}),
            ("put", "/api/settings", {"max_concurrency": 2}),
            ("post", "/api/tokens", {"name": "x"}),
        ):
            r = c.request(method.upper(), url, headers=headers, json=body)
            assert r.status_code == 403, (url, r.status_code, r.text[:200])
            assert r.json()["detail"] == "computer-only tokens may only call /api/computer/*"
    state.db.close()


def test_migration_http_level_switch_on_and_off(tmp_path):
    """W5: an old install's api_enabled gate is honored over HTTP, both ways."""
    import sqlite3

    from mrouteagent.app import create_app
    from starlette.testclient import TestClient

    for old_on in (False, True):
        path = tmp_path / f"migrate_{old_on}.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
              token TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL,
              created_at REAL NOT NULL, last_used_at REAL, external INTEGER NOT NULL DEFAULT 0,
              admin INTEGER NOT NULL DEFAULT 0, terminal INTEGER NOT NULL DEFAULT 0,
              webhook INTEGER NOT NULL DEFAULT 0, computer INTEGER NOT NULL DEFAULT 0);
        """)
        value = "nat_ext"
        conn.execute("INSERT INTO settings(key, value) VALUES('api_enabled', ?)", (json.dumps(old_on),))
        conn.execute(
            "INSERT INTO tokens(name, token, token_hash, prefix, created_at, external, admin, terminal) "
            "VALUES('ext', ?, ?, 'nat_ext', 0, 1, 1, 1)", (value, hash_token(value)))
        conn.commit()
        conn.close()
        s = State(path)
        assert s.db.get_setting("api_enabled") is old_on
        with TestClient(create_app(s)) as c:
            body = {"source": "dingtalk", "conversation": "x", "message_id": "m1", "text": "hi"}
            r = c.post("/api/integrations/messages", json=body, headers={"Authorization": f"Bearer {value}"})
            assert r.status_code == (200 if old_on else 404), (old_on, r.status_code, r.text[:200])
        s.db.close()


def test_public_url_validation():
    assert access.validate_public_url("") == ""
    assert access.validate_public_url("https://example.com/a/b/") == "https://example.com/a/b"
    assert access.validate_public_url("http://localhost:8730") == "http://localhost:8730"
    assert access.validate_public_url("https://[::1]:8730/prefix") == "https://[::1]:8730/prefix"
    for bad in ("ftp://example.com", "https://u:p@example.com", "https://example.com/?a=1",
                "https://example.com/#x", "https://exa mple.com", "https://example.com/a/../b",
                "https://example.com/a'b", "https://example.com\\x", "https://example.com/(x)",
                "https://example.com:99999", "https://example.com/\u200b"):
        with pytest.raises(access.PublicUrlError):
            access.validate_public_url(bad)


@pytest.fixture
def state(tmp_path):
    s = State(tmp_path / "data.db")
    return s


def _make_panel(state):
    return TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})


def test_panel_permission_and_api_entry_matrix(state, tmp_path):
    admin = _make_panel(state)
    # API 入口白名单：无 panel 令牌仍可到达具体 handler（非 403）
    api_only = admin.post("/api/tokens", json={"name": "api-only", "api": True, "panel": False}).json()["token"]
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {api_only}"})
    assert c.post("/api/auth/check").status_code == 403
    assert c.post("/api/sessions", json={"cwd": str(tmp_path)}).status_code == 403
    assert c.put("/api/settings", json={"max_concurrency": 2}).status_code == 403
    assert c.post("/api/integrations/messages", json={}).status_code != 403
    assert c.get("/api/integrations/status").status_code != 403
    assert c.get("/api/integrations/events").status_code != 403
    assert c.post("/api/assistants/webhook", json={}).status_code != 403
    assert c.post("/api/assistants/events", json={}).status_code != 403
    assert c.get("/api/assistants/webhook/tasks/rcpt_missing").status_code != 403
    # every write route under /api is explicitly classified
    app = create_app(state).app.app  # ComputerGate(McpSwitch(app))
    routes = [(r.methods, r.path) for r in app.routes if hasattr(r, "methods") and hasattr(r, "path")
              and r.path.startswith("/api/")]
    for methods, path in routes:
        write = [m for m in methods if m in ("POST", "PUT", "DELETE", "PATCH")]
        if not write:
            continue
        method = write[0]
        concrete = path.replace("{task_id}", "rcpt_missing").replace("{tid}", "1")
        concrete = concrete.replace("{session_id}", "s_x").replace("{id}", "x")
        response = c.request(method, concrete)
        if access.is_api_entry_path(method, "/api" + path.replace("{task_id}", "x").replace("{session_id}", "x")
                                    .replace("{tid}", "x").replace("{id}", "x")):
            assert response.status_code != 403, (method, path, response.status_code)
        else:
            assert response.status_code == 403, (method, path, response.status_code)
    assert admin.post("/api/auth/check").json()["panel"] is True


def test_token_rules_and_legacy_names(state):
    admin = _make_panel(state)
    default = admin.get("/api/tokens").json()[0]
    assert admin.post("/api/tokens", json={"name": "api1", "external": True, "webhook": False}).json()["api"] is True
    assert admin.post("/api/tokens", json={"name": "api2", "external": False, "webhook": False}).json()["api"] is False
    made = admin.post("/api/tokens", json={"name": "mixed", "api": False, "external": True}).json()
    assert made["api"] is False and "external" not in made
    # panel=false implies terminal=false; admin/terminal with panel=false is 400
    r = admin.post("/api/tokens", json={"name": "no-panel", "panel": False, "admin": True})
    assert r.status_code == 400
    r = admin.post("/api/tokens", json={"name": "no-panel", "panel": False, "terminal": True})
    assert r.status_code == 400
    r = admin.post("/api/tokens", json={"name": "no-panel", "panel": False, "admin": False})
    assert r.status_code == 200 and r.json()["terminal"] is False and r.json()["panel"] is False
    assert admin.put(f"/api/tokens/{r.json()['id']}", json={"terminal": True}).status_code == 400
    # updating with admin=true turns panel back on

    r2 = admin.put(f"/api/tokens/{r.json()['id']}", json={"admin": True})
    assert r2.status_code == 200 and r2.json()["token"]["panel"] is True
    # last administrator cannot step down (a second admin was created above)
    admin.put(f"/api/tokens/{r.json()['id']}", json={"admin": False, "panel": True})
    assert admin.put(f"/api/tokens/{default['id']}", json={"admin": False, "panel": False}).status_code == 400


def test_retired_settings_and_new_settings(state):
    admin = _make_panel(state)
    for key in access.RETIRED_SETTINGS:
        r = admin.put("/api/settings", json={key: True if key != "shared_public_url" else "http://x"})
        assert r.status_code == 400 and key in r.json()["detail"]
    settings = admin.get("/api/settings").json()
    assert settings["public_url"] == "" and settings["a2a_main"] is True and settings["shared_upload_max_mb"] == 50
    assert "integration_enabled" not in settings and "api_enabled" not in settings
    assert admin.put("/api/settings", json={"public_url": "https://example.com/p/"}).status_code == 200
    assert admin.get("/api/settings").json()["public_url"] == "https://example.com/p"
    assert admin.put("/api/settings", json={"public_url": "ftp://x"}).status_code == 400
    assert admin.put("/api/settings", json={"shared_upload_max_mb": 0}).status_code == 400
    plain = admin.post("/api/tokens", json={"name": "plain"}).json()["token"]
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {plain}"})
    assert c.put("/api/settings", json={"public_url": "https://evil.example"}).status_code == 403
    assert c.put("/api/settings", json={"a2a_main": False}).status_code == 403
    assert c.put("/api/settings", json={"shared_upload_max_mb": 12}).status_code == 200


def test_terminal_websocket_requires_panel(state, tmp_path):
    # A panel=false token is refused at handshake (close code 4403).
    admin = _make_panel(state)
    token = admin.post("/api/tokens", json={"name": "no-panel", "panel": False, "terminal": False}).json()["token"]
    c = TestClient(create_app(state))
    with c.websocket_connect("/api/terminal") as ws:
        ws.send_text(json.dumps({"type": "auth", "token": token}))
        with pytest.raises(Exception):
            ws.receive_text()


def test_public_url_verify_ping_and_card(state, tmp_path):
    admin = _make_panel(state)
    assert admin.post("/api/settings/public-url/verify", json={"public_url": ""}).status_code == 400
    assert admin.post("/api/settings/public-url/verify", json={"public_url": "ftp://x"}).status_code == 400
    token = admin.post("/api/tokens", json={"name": "plain"}).json()["token"]
    plain = TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"})
    assert plain.post("/api/settings/public-url/verify", json={"public_url": "http://127.0.0.1:9"}).status_code == 403
    # server-side probe reasons on an unreachable local port
    out = admin.post("/api/settings/public-url/verify", json={"public_url": "http://127.0.0.1:9"}).json()
    assert out["ping"]["ok"] is False and out["ping"]["reason"] == "connect"
    # live ping via a local HTTP server returning this process's ping id
    import http.server
    import threading

    ping_id = state.ping_id

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.endswith("/shared/-/ping"):
                body = json.dumps({"mrouteagent": ping_id}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        out = admin.post("/api/settings/public-url/verify", json={"public_url": url}).json()
        assert out["ping"]["ok"] is True
        assert out["card"] is None  # api_enabled=false -> no card check
        assert admin.post("/api/settings/public-url/verify",
                          json={"public_url": url}).json()["ping"]["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
