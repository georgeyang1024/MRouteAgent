"""ADR 0142/0144/0145 A2A 1.0 server: catalog, cards, auth order, isolation."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents
from mrouteagent.app import State, create_app
from mrouteagent.cli import main as cli_main


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(tmp_path / "agents"))
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    s.agent.http = FakeLLM({"m": [sse("A2A answer")]}).client()
    # 默认无任何令牌勾 api；含冒号的令牌名钉住安全清单风险 3。
    s.a2a_token = s.db.create_token("we:hook")["token"]
    return s


def _rpc(headers, method="SendMessage", text="hi", message_id="m1", task_id="", params=None):
    body = params if params is not None else {
        "message": {"messageId": message_id, "role": "ROLE_USER",
                    "parts": [{"text": text}], **({"taskId": task_id} if task_id else {})}
    }
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": body}


def _send(c, token, *, message_id="m1", text="hi", task_id="", immediate=False):
    params = {"message": {"messageId": message_id, "role": "ROLE_USER",
                          "parts": [{"text": text}], **({"taskId": task_id} if task_id else {})}}
    if immediate:
        params["configuration"] = {"returnImmediately": True}
    return c.post("/a2a/agents/main", json=_rpc({}, params=params),
                  headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"})


def test_default_off_and_auth_order(state):
    c = TestClient(create_app(state))
    assert c.get("/.well-known/agent-card.json").status_code == 404
    assert c.get("/a2a/agents").status_code == 404
    assert _send(c, state.a2a_token).status_code == 404
    # 勾一个 api 令牌后名片、目录出现
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    tok = state.db.list_tokens()[-1]
    assert c.put(f"/api/tokens/{tok['id']}", json={"api": True}, headers=admin).status_code == 200
    card = c.get("/.well-known/agent-card.json")
    assert card.status_code == 200 and "ETag" in card.headers
    assert card.headers["cache-control"] == "public, max-age=60"
    assert card.json()["name"] == "通用 Agent"
    assert c.get("/a2a/agents").json()[0]["name"] == "main"
    # 401 -> 403 -> 404 order
    assert _send(c, "nat_invalid").status_code == 401
    assert _send(c, state.db.new_default_token).status_code == 403  # valid but no api
    assert c.get("/a2a/agents/nope/.well-known/agent-card.json").status_code == 404
    assert c.post("/a2a/agents/nope", json=_rpc({}, params={}),
                  headers={"Authorization": f"Bearer {state.a2a_token}", "A2A-Version": "1.0"}).status_code == 404
    assert c.post("/a2a/agents/main", json=_rpc({}, params={}),
                  headers={"Authorization": f"Bearer {state.a2a_token}", "A2A-Version": "0.3"}).status_code == 400


def test_main_task_completed_isolated_and_idempotent(state):
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    c = TestClient(create_app(state))
    tok = state.db.list_tokens()[-1]
    c.put(f"/api/tokens/{tok['id']}", json={"api": True}, headers=admin)
    r = _send(c, state.a2a_token, message_id="same-1")
    assert r.status_code == 200
    task = r.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert task["status"]["message"]["parts"][0]["text"] == "A2A answer"
    assert task["artifacts"][0]["parts"][0]["text"] == "A2A answer"
    assert "history" not in task
    aid = task["id"]
    # isolated by tasks.meta.a2a_token_id, not by parsing caller name with ':'
    rows = state.db.all("SELECT id, meta, caller, cwd FROM tasks")
    assert len(rows) == 1
    assert rows[0]["caller"] == f"a2a:{tok['id']}"  # 冒号令牌名不进 caller（风险 3）
    meta = json.loads(rows[0]["meta"])
    assert meta["a2a"]["token_id"] == tok["id"]
    assert meta["a2a"]["token_name"] == "we:hook"
    assert Path(rows[0]["cwd"]) == Path(state.db.path).parent / "a2a" / "we_hook-2"
    # messageId idempotency
    r2 = _send(c, state.a2a_token, message_id="same-1")
    assert r2.json()["result"]["task"]["id"] == aid
    # GetTask with another token returns not found (no existence leak)
    other = state.db.create_token("other", api=True)["token"]
    get_rpc = _rpc({}, method="GetTask", params={"id": aid})
    denied = c.post("/a2a/agents/main", json=get_rpc,
                    headers={"Authorization": f"Bearer {other}", "A2A-Version": "1.0"}).json()
    assert "error" in denied and denied["error"]["code"] != 0
    own = c.post("/a2a/agents/main", json=get_rpc,
                 headers={"Authorization": f"Bearer {state.a2a_token}", "A2A-Version": "1.0"})
    assert own.json()["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
    # terminal task cannot be appended
    append = _send(c, state.a2a_token, message_id="m2", text="again", task_id=aid)
    assert append.status_code == 200
    assert "error" in append.json()


def test_return_immediately_and_custom_agent_card(state, tmp_path):
    admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
    c = TestClient(create_app(state))
    tok = state.db.list_tokens()[-1]
    c.put(f"/api/tokens/{tok['id']}", json={"api": True}, headers=admin)
    state.db.set_setting("a2a_main", False)
    assert c.get("/.well-known/agent-card.json").status_code == 404
    assert c.get("/a2a/agents").json() == []
    # publish a custom agent by editing YAML
    agent_file = Path(agents.system_agents_dir()) / "helper.yaml"
    agent_file.parent.mkdir(parents=True, exist_ok=True)
    agent_file.write_text("name: Helper\ndescription: helper agent\na2a: true\nskills:\n  - research\n",
                          encoding="utf-8")
    try:
        entries = c.get("/a2a/agents").json()
        assert [e["name"] for e in entries] == ["helper"]
        card = c.get("/a2a/agents/helper/.well-known/agent-card.json")
        assert card.status_code == 200 and card.json()["name"] == "Helper"
        assert card.json()["skills"][0]["name"] == "research"
        assert "ETag" in card.headers
        assert _send(c, state.a2a_token).status_code == 404  # main is off
    finally:
        agent_file.unlink()


def test_serve_rejects_second_port(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main(["serve", "--a2a-port", "9999"])
    assert exc.value.code != 0
    assert "--a2a-port" in capsys.readouterr().err
