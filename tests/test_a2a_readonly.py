"""ADR 0142/0145; spec §3.4/§5: A2A custom-agent session read-only and panel views."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents
from mrouteagent.app import State, create_app


@pytest.fixture
def a2a_state(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(tmp_path / "agents"))
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    s.agent.http = FakeLLM({"m": [sse("A2A custom answer")]}).client()
    s.db.set_setting("public_url", "http://example.com")
    agent_file = Path(agents.system_agents_dir()) / "helper.yaml"
    agent_file.parent.mkdir(parents=True, exist_ok=True)
    agent_file.write_text("# keep this comment\nname: Helper\ndescription: helper\na2a: true\n",
                          encoding="utf-8")
    tok = s.db.create_token("we:hook", api=True)
    return s, tok, agent_file


def _send_custom(c, token, *, message_id="cm1", context_id="ctx-1", text="hello"):
    params = {"message": {"messageId": message_id, "role": "ROLE_USER",
                          "contextId": context_id, "parts": [{"text": text}]}}
    return c.post("/a2a/agents/helper",
                  json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": params},
                  headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"})


def test_custom_agent_session_binding_and_panel_readonly(a2a_state):
    s, tok, agent_file = a2a_state
    c = TestClient(create_app(s))
    r = _send_custom(c, tok["token"])
    assert r.status_code == 200
    task = r.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    # one A2A chat session bound to (token_id, agent, contextId), hidden from /api/sessions
    sessions = s.db.all("SELECT * FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")
    assert len(sessions) == 1
    sid = sessions[0]["id"]
    assert sessions[0]["agent"] == "helper"
    assert sessions[0]["caller"] == f"a2a:{tok['id']}"
    opts = json.loads(sessions[0]["options"])
    for off in ("project_mcp", "skills", "project_instructions", "system_instructions",
                "vision", "schedules", "memory", "tasks"):
        assert opts[off] is False
    assert c.get("/api/sessions").json()["items"] == []
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    assert c.get("/api/a2a/sessions").json()[0]["id"] == sid
    # 409 paths (spec §3.4)
    for method, path, body in [
        ("POST", f"/api/sessions/{sid}/messages", {"text": "hi"}),
        ("POST", f"/api/sessions/{sid}/compact", {}),
        ("PUT", f"/api/sessions/{sid}", {"title": "renamed"}),
        ("POST", f"/api/sessions/{sid}/refresh", None),
        ("POST", f"/api/sessions/{sid}/schedules", {"prompt": "x", "kind": "once", "at": 9999999999}),
        ("POST", f"/api/sessions/{sid}/changes/revert-record", {"path": "a", "index": 0}),
        ("POST", f"/api/sessions/{sid}/changes/revert-file", {"path": "a"}),
        ("POST", f"/api/sessions/{sid}/changes/apply", {"path": "a", "content": "x", "base": ""}),
        ("POST", f"/api/sessions/{sid}/git-changes/discard", {"path": "a"}),
        ("POST", f"/api/sessions/{sid}/git-changes/discard-hunk", {"path": "a", "index": 0, "header": "", "body": []}),
        ("POST", f"/api/sessions/{sid}/git-changes/apply", {"path": "a", "content": "x"}),
    ]:
        resp = c.request(method, path, json=body, headers=panel)
        assert resp.status_code == 409, (method, path, resp.status_code, resp.text)
    rid = s.db.all("SELECT id FROM tasks WHERE session_id = ?", (sid,))[0]["id"]
    assert c.delete(f"/api/tasks/{rid}", headers=panel).status_code == 409
    # allowed: /changes/close, cancel task (no row deletion), delete/restore session
    assert c.post(f"/api/sessions/{sid}/changes/close", json={"reverts": [], "applies": []},
                  headers=panel).status_code == 200
    assert c.post(f"/api/tasks/{rid}/cancel", headers=panel).status_code == 200
    assert s.db.get_task(rid) is not None
    assert c.delete(f"/api/sessions/{sid}", headers=panel).status_code == 200
    assert c.post(f"/api/sessions/{sid}/restore", headers=panel).status_code == 200


def test_a2a_schedule_put_only_allows_disable(a2a_state):
    s, tok, agent_file = a2a_state
    c = TestClient(create_app(s))
    assert _send_custom(c, tok["token"], message_id="sched1", context_id="ctx-s").status_code == 200
    sid = s.db.one("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")["id"]
    from mrouteagent import schedules as sched
    row = sched.create_schedule(s.db, sid, "ping", "cron", cron="0 9 * * *")
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    # enable or changing the prompt is refused; only {"enabled": false} is allowed
    assert c.put(f"/api/schedules/{row['id']}", json={"enabled": True}, headers=panel).status_code == 409
    assert c.put(f"/api/schedules/{row['id']}", json={"prompt": "changed"}, headers=panel).status_code == 409
    assert c.put(f"/api/schedules/{row['id']}", json={"enabled": False, "prompt": "x"},
                 headers=panel).status_code == 409
    assert c.put(f"/api/schedules/{row['id']}", json={"enabled": False}, headers=panel).status_code == 200
    assert sched.get_schedule(s.db, row["id"])["enabled"] == 0
    assert c.put(f"/api/schedules/{row['id']}", json={"enabled": True}, headers=panel).status_code == 409
    assert c.delete(f"/api/schedules/{row['id']}", headers=panel).status_code == 200


def test_a2a_panel_agents_and_in_place_yaml_toggle(a2a_state):
    s, tok, agent_file = a2a_state
    c = TestClient(create_app(s))
    s.db.set_setting("a2a_main", False)
    items = c.get("/api/a2a/agents").json()
    assert [i["name"] for i in items] == ["main", "helper"]
    assert items[0]["a2a"] is False and items[0]["card_url"] == ""
    assert items[1]["a2a"] is True and items[1]["display_name"] == "Helper"
    assert items[1]["card_url"] == "http://example.com/a2a/agents/helper/.well-known/agent-card.json"
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    r = c.put("/api/agents/system/helper", json={"a2a": False}, headers=panel)
    assert r.status_code == 200
    text = agent_file.read_text(encoding="utf-8")
    assert text.startswith("# keep this comment\n") and "a2a: false" in text
    assert c.get("/api/a2a/agents").json()[1]["a2a"] is False
    assert c.put("/api/agents/system/helper", json={"a2a": True, "name": "X"}, headers=panel).status_code == 400
    assert c.put("/api/settings", json={"a2a_main": True}, headers=panel).status_code == 200
    assert c.get("/api/a2a/agents").json()[0]["card_url"] == "http://example.com/.well-known/agent-card.json"
    # prompt preview does not include share_id
    p = c.get("/api/a2a/prompt-preview", params={"agent": "main"}).json()
    assert "system_prompt" in p and "share_id" not in json.dumps(p)


def test_a2a_prompt_preview_applies_fixed_off_switches(a2a_state):
    s, tok, agent_file = a2a_state
    for key in ("default_session_mcp", "default_session_system_mcp", "default_session_skills",
                "default_session_system", "default_session_schedules", "default_session_tasks",
                "default_session_project_instructions", "default_session_system_instructions",
                "default_session_memory"):
        s.db.set_setting(key, True)
    c = TestClient(create_app(s))
    p = c.get("/api/a2a/prompt-preview", params={"agent": "helper"}).json()
    tools = json.loads(p["tools"])
    names = [t["function"]["name"] for t in tools]
    assert not any(n.startswith(("schedule_", "memory_")) for n in names)
    assert "load_skill" not in names
    assert "mcp__mrouteagent__submit_tasks" not in names and "exec_run_then" not in names
    prompt = p["system_prompt"]
    assert "<memory>" not in prompt and "<parallel_tasks>" not in prompt
    # The session preview of a live A2A conversation uses the same a2a slot.
    assert _send_custom(c, tok["token"], message_id="pv1", context_id="ctx-pv").status_code == 200
    sid = s.db.one("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")["id"]
    p2 = c.get("/api/a2a/prompt-preview", params={"session": sid}).json()
    names2 = [t["function"]["name"] for t in json.loads(p2["tools"])]
    assert "memory_search" not in names2 and "load_skill" not in names2
    assert "schedule_create" not in names2
