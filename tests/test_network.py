"""Listening beyond this machine (ADR 0044): the address comes from --host or
MROUTEAGENT_HOST and stays local by default; the panel works from a LAN IP, while
pages from anywhere else, host names included, are still turned away."""
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model
from mrouteagent import cli
from mrouteagent.api import allowed_origin
from mrouteagent.app import State, create_app

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
LAN = "192.0.2.10:8730"  # a documentation address standing in for this machine on a LAN


@pytest.fixture
def state(tmp_path):
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    s.agent.http = FakeLLM({}).client()
    return s


def test_the_address_is_local_unless_asked(monkeypatch):
    monkeypatch.delenv("MROUTEAGENT_HOST", raising=False)
    assert cli.serve_host(None) == "127.0.0.1"
    monkeypatch.setenv("MROUTEAGENT_HOST", "0.0.0.0")
    assert cli.serve_host(None) == "0.0.0.0"
    assert cli.serve_host("192.0.2.10") == "192.0.2.10"  # the flag wins over the variable


def test_which_pages_may_use_the_api():
    assert allowed_origin("http://127.0.0.1:5173", LAN)  # this machine, any port (the dev server)
    assert allowed_origin("http://localhost:8730", "localhost:8730")
    assert allowed_origin(f"http://{LAN}", LAN)  # the panel opened by IP
    assert allowed_origin("http://[2001:db8::1]:8730", "[2001:db8::1]:8730")
    assert not allowed_origin("http://192.0.2.99:8730", LAN)  # another machine's page
    assert not allowed_origin("http://192.0.2.10:9999", LAN)  # another port is another origin
    # a host name could be pointed at this service by any web page
    assert not allowed_origin("http://rebind.example:8730", "rebind.example:8730")
    assert not allowed_origin("https://evil.example", LAN)
    assert not allowed_origin("null", LAN)


def test_the_panel_works_from_a_lan_address(state, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    token = {"Authorization": f"Bearer {state.db.new_default_token}"}
    c = TestClient(create_app(state, host="0.0.0.0"), base_url=f"http://{LAN}")
    same = {"Origin": f"http://{LAN}", **token}
    assert c.get("/api/sessions", headers=same).status_code == 200
    assert c.post("/api/sessions", json={"cwd": str(work)}, headers=same).status_code == 200
    # the token is still required from there
    assert c.post("/api/sessions", json={"cwd": str(work)},
                  headers={"Origin": f"http://{LAN}"}).status_code == 401
    # and a page from elsewhere is still refused before the token is looked at
    other = c.post("/api/sessions", json={"cwd": str(work)},
                   headers={"Origin": "http://192.0.2.99:8730", **token})
    assert other.status_code == 403 and "cross-origin" in other.json()["detail"]


def test_mcp_answers_a_lan_address_only_when_listening_there(tmp_path):
    headers = {"Accept": "application/json, text/event-stream", "Host": LAN}
    local = State(tmp_path / "a" / "data.db")
    with TestClient(create_app(local), headers={"Authorization": f"Bearer {local.db.new_default_token}"}) as c:
        assert c.post("/mcp", json=INIT, headers=headers).status_code != 200  # local only: foreign Host refused
    lan = State(tmp_path / "b" / "data.db")
    with TestClient(create_app(lan, host="0.0.0.0"),
                    headers={"Authorization": f"Bearer {lan.db.new_default_token}"}) as c:
        assert c.post("/mcp", json=INIT, headers=headers).status_code == 200
    bare = State(tmp_path / "c" / "data.db")
    with TestClient(create_app(bare, host="0.0.0.0")) as c:
        assert c.post("/mcp", json=INIT, headers=headers).status_code == 401  # still needs the token
