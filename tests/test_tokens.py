"""Access tokens: the first one is generated on first start; writes and the
MCP endpoint need one, reads stay open, and the panel manages the rest."""
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8730"}


@pytest.fixture
def state(tmp_path):
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    s.agent.http = FakeLLM({"m": [sse("hi there")]}).client()
    return s


def test_first_start_generates_a_default_token(tmp_path):
    s = State(tmp_path / "data.db")
    tokens = s.db.list_tokens()
    assert len(tokens) == 1 and tokens[0]["name"] == "default"
    assert tokens[0]["prefix"].startswith("nat_")
    assert tokens[0]["admin"] and tokens[0]["terminal"] and tokens[0]["panel"] and not tokens[0]["api"]  # ADR 0061/0146
    assert s.db.promoted_admin is None
    assert s.db.new_default_token and s.db.new_default_token.startswith("nat_")
    s.db.close()
    s2 = State(tmp_path / "data.db")
    assert s2.db.new_default_token is None  # the second start keeps the existing token
    assert len(s2.db.list_tokens()) == 1
    s2.db.close()


def test_writes_need_a_token_but_reads_do_not(state, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    c = TestClient(create_app(state))
    assert c.get("/api/sessions").status_code == 200
    assert c.get("/api/settings").status_code == 200
    # the token list is no open read: only an administrator token gets it (ADR 0061)
    assert c.get("/api/tokens").status_code == 401
    assert c.get("/api/tokens", headers={"Authorization": "Bearer nat_wrong"}).status_code == 401
    signed_in = c.get("/api/tokens", headers={"Authorization": f"Bearer {state.db.new_default_token}"}).json()
    assert len(signed_in) == 1 and "token_hash" not in signed_in[0]
    assert signed_in[0]["token"] == state.db.new_default_token  # the panel's copy button
    r = c.post("/api/sessions", json={"cwd": str(work)})
    assert r.status_code == 401 and "access token" in r.json()["detail"]
    assert "bearer" in r.headers["www-authenticate"].lower()
    assert c.put("/api/settings", json={"max_concurrency": 2}).status_code == 401
    assert c.delete("/api/sessions/s_x").status_code == 401
    assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401


def test_bearer_and_custom_header_both_work(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    for i, make_headers in enumerate((lambda t: {"Authorization": f"Bearer {t}"}, lambda t: {"X-Api-Token": t})):
        state = State(tmp_path / f"db{i}" / "data.db")  # one state per context: the lifespan closes its database
        with TestClient(create_app(state), headers=make_headers(state.db.new_default_token)) as c:
            assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 200
            assert c.post("/api/sessions", json={"cwd": str(work)}).status_code == 200
    state = State(tmp_path / "db2" / "data.db")
    with TestClient(create_app(state), headers={"Authorization": "Bearer nope"}) as c:
        assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401
        assert c.post("/api/sessions", json={"cwd": str(work)}).status_code == 401


def test_the_panel_manages_tokens(state, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    token = state.db.new_default_token
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"})
    created = c.post("/api/tokens", json={"name": "claude code"}).json()
    assert created["name"] == "claude code" and created["token"].startswith("nat_")
    rows = c.get("/api/tokens").json()
    assert len(rows) == 2 and all(r["token"].startswith("nat_") for r in rows)  # copyable from the list
    # the new token works as soon as it exists
    c2 = TestClient(create_app(state), headers={"Authorization": f"Bearer {created['token']}"})
    assert c2.post("/api/sessions", json={"cwd": str(work)}).status_code == 200
    # tokens are removable until one is left
    assert c.delete(f"/api/tokens/{created['id']}").json() == {"ok": True}
    default_id = next(r["id"] for r in c.get("/api/tokens").json() if r["name"] == "default")
    last = c.delete(f"/api/tokens/{default_id}")
    assert last.status_code == 400 and "last" in last.json()["detail"]
    assert c.delete("/api/tokens/9999").status_code == 404
    assert len(c.get("/api/tokens").json()) == 1


def test_successful_writes_are_recorded_on_the_token(state, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})
    c.post("/api/sessions", json={"cwd": str(work)})
    row = c.get("/api/tokens").json()[0]
    assert row["last_used_at"]


def test_a_token_from_before_values_were_stored_still_works(state, tmp_path):
    """Rows from the hash-only days have no copyable value but keep authenticating."""
    from mrouteagent.auth import hash_token

    work = tmp_path / "work"
    work.mkdir()
    legacy = "nat_legacy_value"
    state.db.execute(
        "INSERT INTO tokens(name, token, token_hash, prefix, created_at) VALUES('old', '', ?, 'nat_l', 0)",
        (hash_token(legacy),),
    )
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {legacy}"})
    assert c.post("/api/sessions", json={"cwd": str(work)}).status_code == 200
    admin = TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})
    old = next(r for r in admin.get("/api/tokens").json() if r["name"] == "old")
    assert "token" not in old  # nothing to copy; the panel shows the hint instead
    assert old["prefix"] == "nat_l"


def test_auth_check_tells_the_panel_whether_a_token_is_valid(state):
    c = TestClient(create_app(state))
    assert c.post("/api/auth/check").status_code == 401
    assert c.post("/api/auth/check", headers={"Authorization": "Bearer nat_wrong"}).status_code == 401
    token = state.db.list_tokens()[0]["token"]
    r = c.post("/api/auth/check", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json() == {"ok": True, "admin": True, "terminal": True,
                                                 "computer": False, "panel": True, "api": False}
    plain = state.db.create_token("plain")["token"]
    r = c.post("/api/auth/check", headers={"Authorization": f"Bearer {plain}"})
    assert r.json() == {"ok": True, "admin": False, "terminal": False,
                        "computer": False, "panel": True, "api": False}


def test_an_old_database_makes_its_oldest_token_the_administrator(tmp_path):
    """Before ADR 0061 there were no permissions: the oldest token becomes the
    administrator, with the terminal; the others get nothing."""
    import sqlite3

    from mrouteagent.auth import hash_token
    from mrouteagent.db import Database

    path = tmp_path / "data.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                 "token TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL, "
                 "created_at REAL NOT NULL, last_used_at REAL, external INTEGER NOT NULL DEFAULT 0)")
    for name in ("first", "second"):
        conn.execute("INSERT INTO tokens(name, token, token_hash, prefix, created_at, external) "
                     "VALUES(?, ?, ?, 'nat_x', 0, 1)", (name, "nat_" + name, hash_token("nat_" + name)))
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.promoted_admin == "first" and db.new_default_token is None
    first, second = db.list_tokens()
    assert (first["admin"], first["terminal"], first["api"]) == (1, 1, 1)
    assert (second["admin"], second["terminal"]) == (0, 0)
    db.close()
    again = Database(path)
    assert again.promoted_admin is None  # once
    again.close()


def test_only_an_administrator_manages_tokens(state, tmp_path):
    admin = TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})
    made = admin.post("/api/tokens", json={"name": "plain"}).json()
    assert (made["admin"], made["api"], made["terminal"]) == (False, False, False)
    assert made["panel"] is True  # 界面操作默认勾着（ADR 0146）
    plain = TestClient(create_app(state), headers={"Authorization": f"Bearer {made['token']}"})
    assert plain.get("/api/tokens").status_code == 403
    assert plain.post("/api/tokens", json={"name": "mine", "admin": True}).status_code == 403
    assert plain.put(f"/api/tokens/{made['id']}", json={"terminal": True}).status_code == 403
    assert plain.delete(f"/api/tokens/{made['id']}").status_code == 403
    assert len(state.db.list_tokens()) == 2
    # everything else stays open to any token
    assert plain.put("/api/settings", json={"max_concurrency": 2}).status_code == 200


def test_administrators_can_be_many_but_never_none(state):
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})
    default_id = state.db.list_tokens()[0]["id"]
    # the last administrator cannot step down or be deleted
    r = c.put(f"/api/tokens/{default_id}", json={"admin": False})
    assert r.status_code == 400 and "last administrator" in r.json()["detail"]
    r = c.delete(f"/api/tokens/{default_id}")
    assert r.status_code == 400 and "last administrator" in r.json()["detail"]
    # ticking administrator ticks the terminal too, unless told otherwise
    ops = c.post("/api/tokens", json={"name": "ops", "admin": True}).json()
    assert ops["admin"] and ops["terminal"]
    keys = c.post("/api/tokens", json={"name": "keys", "admin": True, "terminal": False}).json()
    assert keys["admin"] and not keys["terminal"]
    bot = c.post("/api/tokens", json={"name": "bot"}).json()
    assert c.put(f"/api/tokens/{bot['id']}", json={"admin": True}).json()["token"]["terminal"] is True
    # the terminal can be taken from an administrator; stepping down keeps it
    assert c.put(f"/api/tokens/{bot['id']}", json={"terminal": False}).json()["token"]["terminal"] is False
    row = c.put(f"/api/tokens/{ops['id']}", json={"admin": False}).json()["token"]
    assert row["admin"] is False and row["terminal"] is True
    # with other administrators around, the first one may step down and lose the list
    assert c.put(f"/api/tokens/{default_id}", json={"admin": False}).status_code == 200
    assert c.get("/api/tokens").status_code == 403
    assert c.put(f"/api/tokens/9999", json={"admin": True}).status_code == 403
    other = TestClient(create_app(state), headers={"Authorization": f"Bearer {keys['token']}"})
    assert other.put("/api/tokens/9999", json={"admin": True}).status_code == 404
    assert other.delete(f"/api/tokens/{bot['id']}").json() == {"ok": True}  # another administrator
    r = other.put(f"/api/tokens/{keys['id']}", json={"admin": False})
    assert r.status_code == 400  # now the last one


def test_token_reset_makes_a_new_administrator(tmp_path, capsys):
    from mrouteagent.cli import main
    from mrouteagent.db import Database

    State(tmp_path / "data.db").db.close()
    main(["token", "--data-dir", str(tmp_path), "--reset"])
    assert "new access token" in capsys.readouterr().out
    db = Database(tmp_path / "data.db")
    (row,) = db.list_tokens()
    assert row["name"] == "default" and row["admin"] and row["terminal"]
    db.close()


def test_the_token_file_is_written_private_and_overwritten(tmp_path):
    import os
    import stat

    from mrouteagent.auth import write_token_file

    path = tmp_path / "token"
    path.write_text("nat_from_an_old_database\n")
    path.chmod(0o644)
    assert write_token_file(tmp_path, "nat_new") == path  # a new database: the old one cannot be valid (ADR 0065)
    assert path.read_text() == "nat_new\n" and stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_a_new_token_reaches_the_token_file_and_its_value_only_a_terminal(tmp_path, capsys):
    from mrouteagent.cli import announce_new_token

    announce_new_token(tmp_path, "nat_secret", "  the first access token", show_value=False)
    out = capsys.readouterr().out
    assert "nat_secret" not in out and str(tmp_path / "token") in out  # serve.log gets the place, not the value
    assert (tmp_path / "token").read_text() == "nat_secret\n"
    announce_new_token(tmp_path, "nat_shown", "  the first access token", show_value=True)
    assert "nat_shown" in capsys.readouterr().out
    # no token file can be written: the value is printed, or nobody would ever get it
    (tmp_path / "blocked").write_text("a file where the data directory should be")
    announce_new_token(tmp_path / "blocked", "nat_only_here", "  the first access token", show_value=False)
    assert "nat_only_here" in capsys.readouterr().out


def test_token_reset_writes_the_token_file(tmp_path, capsys):
    from mrouteagent.cli import main

    State(tmp_path / "data.db").db.close()
    (tmp_path / "token").write_text("nat_old\n")
    main(["token", "--data-dir", str(tmp_path), "--reset"])
    new = (tmp_path / "token").read_text().strip()
    assert new != "nat_old" and new in capsys.readouterr().out  # a person ran it: the value is shown too


def test_listing_tokens_of_a_new_data_directory_hands_over_its_first_token(tmp_path, capsys):
    from mrouteagent.cli import main

    main(["token", "--data-dir", str(tmp_path)])
    token = (tmp_path / "token").read_text().strip()
    assert token.startswith("nat_") and token in capsys.readouterr().out
