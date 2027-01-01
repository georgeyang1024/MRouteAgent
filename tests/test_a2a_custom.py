"""A2A 自定义 Agent（spec §3.3/§3.5）：固定关 7 项、YAML 开关、会话复用、
模型每轮核对、append 拒绝、send_message 本会话校验与结果链接替换。"""

from __future__ import annotations

import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import a2a, agents, shared, skills
from mrouteagent.app import State, create_app


def _write_agent(root: Path, name: str, text: str = "description: helper\na2a: true\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _rpc_send(c, token, name="helper", *, message_id="m1", context_id="ctx-1", text="hi",
              task_id="", immediate=False):
    message = {"messageId": message_id, "role": "ROLE_USER", "parts": [{"text": text}]}
    if context_id:
        message["contextId"] = context_id
    if task_id:
        message["taskId"] = task_id
    params = {"message": message}
    if immediate:
        params["configuration"] = {"returnImmediately": True}
    return c.post(f"/a2a/agents/{name}",
                  json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": params},
                  headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    agents_root = tmp_path / "system" / "agents"
    skills_root = tmp_path / "system" / "skills"
    agents_root.mkdir(parents=True)
    skills_root.mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(agents_root))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(skills_root))
    data = tmp_path / "data"
    data.mkdir()
    s = State(data / "data.db")
    s.db.set_setting("model_sort_chat", "low")
    add_model(s.db, "a", tier=1)
    add_model(s.db, "b", tier=2)
    fake = FakeLLM({"a": [sse("ok a")], "b": [sse("ok b")]})
    s.agent.http = fake.client()
    tok = s.db.create_token("we:hook", api=True)
    _write_agent(agents_root, "helper")
    yield s, tok, agents_root, skills_root, fake
    s.db.close()


def _set_all_chat_defaults_on(db):
    for key in ("default_session_mcp", "default_session_system_mcp", "default_session_skills",
                "default_session_system", "default_session_schedules", "default_session_tasks",
                "default_session_bash_bg", "default_session_modify_exec",
                "default_session_project_instructions", "default_session_system_instructions",
                "default_session_vision", "default_session_memory"):
        db.set_setting(key, True)


def _mark_agent_module(monkeypatch):
    import mrouteagent.agent as agent_mod
    p = Path(agent_mod.SYSTEM_INSTRUCTIONS_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("SYSTEM-INSTR-MARK\n", encoding="utf-8")


def _tool_names(body):
    return [t["function"]["name"] for t in body.get("tools") or []]


def _name_schema(body, name):
    return next(t["function"] for t in body.get("tools") or [] if t["function"]["name"] == name)


def test_custom_agent_fixed_off_defaults(env, tmp_path, monkeypatch):
    s, tok, agents_root, skills_root, fake = env
    _set_all_chat_defaults_on(s.db)
    _mark_agent_module(monkeypatch)
    # A skill that is available to the system, and project/system MCP servers.
    sk = skills_root / "myskill"
    sk.mkdir()
    (sk / "SKILL.md").write_text("---\nname: myskill\ndescription: x\n---\nSKILL-BODY-MARK\n",
                                 encoding="utf-8")
    schema = {"type": "function",
              "function": {"name": "mcp__proj__demo", "description": "", "parameters": {}}}
    sys_schema = {"type": "function",
                  "function": {"name": "mcp__sys__demo", "description": "", "parameters": {}}}
    monkeypatch.setattr(s.project_mcp, "tools_for", lambda cwd: [("mcp__proj__demo", schema, object(), "x")])
    monkeypatch.setattr(s.downstream, "tools", lambda: [
        ("mcp__sys__demo", sys_schema, SimpleNamespace(name="sys"), "y")])
    monkeypatch.setattr(skills, "attach", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("skills.attach must not run for A2A messages")))
    cwd = a2a.workdir_for(s.db, tok, "helper", "ctx-1")
    Path(cwd, "AGENTS.md").write_text("PROJECT-INSTR-MARK\n", encoding="utf-8")
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="m1", context_id="ctx-1", text="/myskill 你好")
    assert r.status_code == 200, r.text
    task = r.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    body = fake.requests[-1]
    names = _tool_names(body)
    assert not any(n.startswith(("schedule_", "memory_", "mcp__")) for n in names), names
    for forbidden in ("write_memory", "write_guidance", "submit_tasks", "load_skill",
                      "exec_run_then", "view_image"):
        assert forbidden not in names, forbidden
    prompt = body["messages"][0]["content"]
    assert "SYSTEM-INSTR-MARK" not in prompt and "PROJECT-INSTR-MARK" not in prompt
    assert "SKILL-BODY-MARK" not in prompt
    assert "<agent_skills>" not in prompt and "<memory>" not in prompt and "<parallel_tasks>" not in prompt
    assert "mcp__mrouteagent__submit_tasks" not in prompt
    # `/skill-name` from an outside caller does not attach or name a skill.
    assert body["messages"][-1]["content"] == "/myskill 你好"
    receipt = s.db.one("SELECT id FROM tasks ORDER BY created_at DESC LIMIT 1")["id"]
    events = s.db.list_events(receipt)
    assert not any(e["type"] == "skills_attached" for e in events)


def test_custom_agent_yaml_memory_subagents_open_and_fixed_clamps_hold(env, tmp_path):
    s, tok, agents_root, skills_root, fake = env
    _set_all_chat_defaults_on(s.db)
    sk = skills_root / "myskill"
    sk.mkdir()
    (sk / "SKILL.md").write_text("---\nname: myskill\ndescription: x\n---\nSKILL-BODY-MARK\n",
                                 encoding="utf-8")
    _write_agent(agents_root, "helper", (
        "description: helper\na2a: true\nmemory: true\nsubagents: true\n"
        "vision: true\nschedules: true\nskills: [myskill]\n"))
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="m1", context_id="ctx-1", text="hi")
    assert r.status_code == 200, r.text
    body = fake.requests[-1]
    names = _tool_names(body)
    assert "memory_search" in names and "write_memory" in names
    assert "mcp__mrouteagent__submit_tasks" in names
    assert "view_image" not in names
    assert not any(n.startswith("schedule_") for n in names) and "exec_run_then" not in names
    submit = _name_schema(body, "mcp__mrouteagent__submit_tasks")
    assert "agent" not in submit["parameters"].get("properties", {})
    prompt = body["messages"][0]["content"]
    assert "<memory>" in prompt and "<parallel_tasks>" in prompt
    assert "<agent_skills>" not in prompt and "SKILL-BODY-MARK" not in prompt


def test_custom_agent_context_binding_and_isolation(env):
    s, tok, agents_root, _, fake = env
    fake.scripts["a"] = [sse("answer one"), sse("answer two"), sse("answer three"),
                         sse("answer four"), sse("answer five"), sse("answer six"),
                         sse("answer seven"), sse("answer eight")]
    fake.scripts["b"] = [sse("b answer")] * 8
    _write_agent(agents_root, "helper2")
    c = TestClient(create_app(s))
    r1 = _rpc_send(c, tok["token"], message_id="c1", context_id="ctx-A", text="first q")
    assert r1.status_code == 200, r1.text
    r2 = _rpc_send(c, tok["token"], message_id="c2", context_id="ctx-A", text="second q")
    assert r2.status_code == 200, r2.text
    sessions = s.db.all("SELECT * FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")
    assert len(sessions) == 1
    sid = sessions[0]["id"]
    assert sessions[0]["agent"] == "helper"
    assert json.loads(sessions[0]["options"])["a2a_context_id"] == "ctx-A"
    # The second turn's model request carries the first turn's history.
    msgs = fake.requests[-1]["messages"]
    assert any(m.get("role") == "user" and m.get("content") == "first q" for m in msgs)
    assert any(m.get("role") == "assistant" and "answer one" in (m.get("content") or "") for m in msgs)
    assert msgs[-1]["content"] == "second q"
    metas = [a2a._task_meta(t) for t in s.db.all("SELECT * FROM tasks ORDER BY created_at")]
    assert [m["a2a"]["context_id"] for m in metas] == ["ctx-A", "ctx-A"]
    # A different token with the same agent and contextId gets its own session.
    other = s.db.create_token("other", api=True)["token"]
    assert _rpc_send(c, other, message_id="c3", context_id="ctx-A", text="hi").status_code == 200
    # So does a different agent with the same token and contextId.
    assert _rpc_send(c, tok["token"], name="helper2", message_id="c4", context_id="ctx-A",
                     text="hi").status_code == 200
    # An empty contextId starts a new session every time (no reuse).
    assert _rpc_send(c, tok["token"], message_id="c5", context_id="", text="hi").status_code == 200
    assert _rpc_send(c, tok["token"], message_id="c6", context_id="", text="hi").status_code == 200
    sessions = s.db.all("SELECT * FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")
    assert len(sessions) == 5
    assert len([x for x in sessions if x["agent"] == "helper"]) == 4
    sid = [x for x in sessions if x["agent"] == "helper" and
           '"a2a_context_id": "ctx-A"' in x["options"]][0]["id"]
    assert sid


def test_custom_agent_reuses_old_bound_session_without_marker(env, tmp_path):
    s, tok, agents_root, _, fake = env
    fake.scripts["a"] = [sse("old ok"), sse("follow ok")]
    fake.scripts["b"] = [sse("b ok")] * 3
    sid = s.tasks.create_session(str(tmp_path), source="chat", title="A2A helper",
                                 caller=f"a2a:{tok['id']}")
    s.db.update_session(sid, agent="helper")
    s.db.insert_task("rcpt_old", "old instruction", str(tmp_path), f"a2a:{tok['id']}", sid,
                     "task", meta={"a2a": {"token_id": tok["id"], "token_name": "we:hook",
                                           "agent": "helper", "context_id": "ctx-old",
                                           "message_id": "old"},
                                   "a2a_token_id": tok["id"], "a2a_agent": "helper",
                                   "a2a_context_id": "ctx-old"})
    s.db.update_task("rcpt_old", status="succeeded", result="old", finished_at=1.0)
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="new1", context_id="ctx-old", text="follow up")
    assert r.status_code == 200, r.text
    sessions = s.db.all("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")
    assert [x["id"] for x in sessions] == [sid]
    assert json.loads(s.db.get_session(sid)["options"])["a2a_context_id"] == "ctx-old"


def test_custom_agent_model_pin_reconcile_and_random_pin(env, tmp_path):
    s, tok, agents_root, _, fake = env
    model_a = s.db.one("SELECT id FROM models WHERE model = 'a'")["id"]
    model_b = s.db.one("SELECT id FROM models WHERE model = 'b'")["id"]
    _write_agent(agents_root, "helper", "description: helper\na2a: true\nmodel: {pin: fake/a}\n")
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="p1", context_id="ctx-p", text="hi")
    assert r.status_code == 200, r.text
    assert fake.requests[-1]["model"] == "a"
    sid = s.db.one("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")["id"]
    assert s.db.get_session(sid)["model_id"] == model_a
    # Pin disabled -> this turn falls back to the chat selection, with a note.
    s.db.execute("UPDATE models SET enabled = 0 WHERE id = ?", (model_a,))
    fake.scripts["b"] = [sse("b answer")] * 5
    r = _rpc_send(c, tok["token"], message_id="p2", context_id="ctx-p", text="hi again")
    assert r.status_code == 200, r.text
    assert fake.requests[-1]["model"] == "b"
    assert s.db.get_session(sid)["model_id"] is None
    receipt = s.db.one("SELECT id FROM tasks ORDER BY created_at DESC LIMIT 1")["id"]
    events = s.db.list_events(receipt)
    notes = [e for e in events if e["type"] == "model_unavailable"]
    assert notes and "固定模型" in (notes[0]["data"] or {}).get("note", "")
    # Re-enabled -> restored automatically on the next turn.
    s.db.execute("UPDATE models SET enabled = 1 WHERE id = ?", (model_a,))
    fake.scripts["a"] = [sse("a answer")] * 5
    r = _rpc_send(c, tok["token"], message_id="p3", context_id="ctx-p", text="restored")
    assert r.status_code == 200 and fake.requests[-1]["model"] == "a"
    assert s.db.get_session(sid)["model_id"] == model_a

    # auto: random is drawn once at session creation and pinned.
    s.scheduler.rng = random.Random(0)
    _write_agent(agents_root, "rand", "description: rand\na2a: true\nmodel: {auto: random}\n")
    r = _rpc_send(c, tok["token"], name="rand", message_id="r1", context_id="ctx-r", text="hi")
    assert r.status_code == 200, r.text
    rsid = s.db.one("SELECT id FROM sessions WHERE agent = 'rand' AND source = 'chat'")["id"]
    pinned = s.db.get_session(rsid)["model_id"]
    assert pinned in (model_a, model_b)
    first_model = fake.requests[-1]["model"]
    r = _rpc_send(c, tok["token"], name="rand", message_id="r2", context_id="ctx-r", text="hi")
    assert r.status_code == 200
    assert s.db.get_session(rsid)["model_id"] == pinned
    assert fake.requests[-1]["model"] == first_model
    # Cooling down does not redraw the pinned model (temporarily another runs).
    s.db.execute("UPDATE models SET cooldown_until = ? WHERE id = ?",
                 (__import__("time").time() + 3600, pinned))
    other_model_id = model_b if pinned == model_a else model_a
    fake.scripts["b" if pinned == model_a else "a"] = [sse("cool")] * 3
    r = _rpc_send(c, tok["token"], name="rand", message_id="r3", context_id="ctx-r", text="hi")
    assert r.status_code == 200
    assert s.db.get_session(rsid)["model_id"] == pinned
    s.db.execute("UPDATE models SET cooldown_until = 0 WHERE id = ?", (pinned,))
    # Disabled pinned model -> redrawn and pinned to the remaining one.
    s.db.execute("UPDATE models SET enabled = 0 WHERE id = ?", (pinned,))
    r = _rpc_send(c, tok["token"], name="rand", message_id="r4", context_id="ctx-r", text="hi")
    assert r.status_code == 200
    assert s.db.get_session(rsid)["model_id"] == other_model_id
    # YAML changed -> reapplied on the next turn.
    _write_agent(agents_root, "rand", "description: rand\na2a: true\nmodel: {pin: fake/a}\n")
    s.db.execute("UPDATE models SET enabled = 1 WHERE id = ?", (model_a,))
    r = _rpc_send(c, tok["token"], name="rand", message_id="r5", context_id="ctx-r", text="hi")
    assert r.status_code == 200
    assert s.db.get_session(rsid)["model_id"] == model_a


def test_custom_agent_random_without_models_fails_without_session(env):
    s, tok, agents_root, _, _ = env
    s.db.execute("UPDATE models SET enabled = 0")
    _write_agent(agents_root, "rand", "description: rand\na2a: true\nmodel: {auto: random}\n")
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], name="rand", message_id="n1", context_id="ctx-n", text="hi")
    assert r.status_code == 200
    task = r.json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert "No model is available" in task["status"]["message"]["parts"][0]["text"]
    assert s.db.all("SELECT * FROM sessions WHERE agent = 'rand'") == []


def test_main_append_running_custom_reject_terminal_and_foreign_token(env, tmp_path):
    s, tok, agents_root, _, fake = env
    cwd = str(tmp_path)
    c = TestClient(create_app(s))
    # A running main A2A task seeded in the DB (no live runner needed).
    msid = s.tasks.create_session(cwd, source="a2a", title="A2A main", caller=f"a2a:{tok['id']}")
    meta = {"a2a": {"token_id": tok["id"], "token_name": "we:hook", "agent": "main",
                    "context_id": "ctx-m", "message_id": "orig"},
            "a2a_token_id": tok["id"], "a2a_token_name": "we:hook", "a2a_agent": "main",
            "a2a_task_id": "a2a_seedtaskid0001", "a2a_context_id": "ctx-m",
            "a2a_message_id": "orig"}
    s.db.insert_task("rcpt_seedmain", "orig", cwd, f"a2a:{tok['id']}", msid, "task", None, meta=meta)
    s.db.update_task("rcpt_seedmain", status="running", started_at=1.0)
    r = _rpc_send(c, tok["token"], name="main", message_id="append1", context_id="ctx-m",
                  text="more info", task_id="a2a_seedtaskid0001", immediate=True)
    assert r.status_code == 200, r.text
    assert "error" not in r.json(), r.text
    rows = s.db.all("SELECT content FROM task_messages WHERE task_id = ?", ("rcpt_seedmain",))
    assert [row["content"] for row in rows] == ["more info"]
    assert [row["content"] for row in s.db.take_queued_messages("rcpt_seedmain")] == ["more info"]
    # Terminal tasks are refused.
    s.db.update_task("rcpt_seedmain", status="succeeded", result="done", finished_at=2.0)
    r = _rpc_send(c, tok["token"], name="main", message_id="append2", context_id="ctx-m",
                  text="again", task_id="a2a_seedtaskid0001")
    assert r.status_code == 200 and "error" in r.json()
    # A custom agent refuses appending to its tasks (even while non-terminal).
    csid = s.tasks.create_session(cwd, source="chat", title="A2A helper",
                                  caller=f"a2a:{tok['id']}")
    s.db.update_session(csid, agent="helper")
    cmeta = {"a2a": {"token_id": tok["id"], "token_name": "we:hook", "agent": "helper",
                     "context_id": "ctx-c", "message_id": "c0"},
             "a2a_token_id": tok["id"], "a2a_token_name": "we:hook", "a2a_agent": "helper",
             "a2a_task_id": "a2a_seedcustom0001", "a2a_context_id": "ctx-c",
             "a2a_message_id": "c0"}
    s.db.insert_task("rcpt_seedcustom", "orig", cwd, f"a2a:{tok['id']}", csid, "task", None, meta=cmeta)
    s.db.update_task("rcpt_seedcustom", status="running", started_at=1.0)
    r = _rpc_send(c, tok["token"], name="helper", message_id="c1", context_id="ctx-c",
                  text="append?", task_id="a2a_seedcustom0001", immediate=True)
    assert r.status_code == 200 and "error" in r.json()
    assert s.db.all("SELECT * FROM task_messages WHERE task_id = ?", ("rcpt_seedcustom",)) == []
    # Another token gets task-not-found and never sees the task's existence.
    other = s.db.create_token("other", api=True)["token"]
    before = len(s.db.all("SELECT id FROM tasks"))
    r = _rpc_send(c, other, name="main", message_id="append3", context_id="ctx-m",
                  text="steal", task_id="a2a_seedtaskid0001")
    assert r.status_code == 200 and "error" in r.json()
    assert len(s.db.all("SELECT id FROM tasks")) == before


def test_custom_a2a_result_rewrites_shared_links(env):
    s, tok, agents_root, _, fake = env
    fake.scripts["a"] = [sse("first ok"), sse("结果见 report.html")]
    fake.scripts["b"] = [sse("b ok")] * 3
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="s1", context_id="ctx-s", text="make file")
    assert r.status_code == 200, r.text
    sid = s.db.one("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")["id"]
    share_id = shared.ensure_share_id(s.db, sid)
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    r = _rpc_send(c, tok["token"], message_id="s2", context_id="ctx-s", text="give link")
    assert r.status_code == 200, r.text
    task = r.json()["result"]["task"]
    text = task["status"]["message"]["parts"][0]["text"]
    assert text == f"结果见 [report.html](http://testserver/shared/{share_id}/report.html)"
    assert task["artifacts"][0]["parts"][0]["text"] == text


async def test_send_message_only_reaches_tasks_spawned_by_this_a2a_session(env, tmp_path):
    s, tok, agents_root, _, fake = env
    c = TestClient(create_app(s))
    r = _rpc_send(c, tok["token"], message_id="o1", context_id="ctx-o", text="hi")
    assert r.status_code == 200, r.text
    sid = s.db.one("SELECT id FROM sessions WHERE source = 'chat' AND caller LIKE 'a2a:%'")["id"]
    receipt = s.db.one("SELECT id FROM tasks WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                       (sid,))["id"]
    parent = s.db.get_task(receipt)
    # A task from another entry (MCP, no parent turn) cannot be reached.
    other = s.tasks.submit("outside task", str(tmp_path), source="mcp")
    # A child of this conversation's turn (its meta names that turn) is allowed.
    cwd = str(tmp_path)
    s.db.insert_task("rcpt_child", "child work", cwd, f"a2a:{tok['id']}", None, "task",
                     meta={"parent_task_id": receipt})

    async def call(target):
        return await s.tasks.tools.call(
            "send_message", {"id": target, "message": "hello"}, caller=f"a2a:{tok['id']}",
            cwd=cwd, parent=parent, settings={})

    text, is_error = await call(other)
    assert is_error and "this A2A conversation" in text
    text, is_error = await call("rcpt_child")
    assert not is_error, text
