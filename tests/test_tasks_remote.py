"""Local dispatch to computers: tasks, chat, team, failures (AC7–AC10, AC12)."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from starlette.testclient import TestClient

from computer_fixtures import isolate_dirs, live_server, make_state, wait_for, wait_task, write_agent
from conftest import FakeLLM, sse
from mrouteagent import agents, computer_transport, computers
from mrouteagent.app import create_app


def add_computer(client, base, token, workdir, cid="office-pc", name="办公室主机", enabled=True):
    r = client.post("/api/computers", json={"id": cid, "name": name, "url": base, "token": token,
                                            "workdir": str(workdir), "enabled": enabled})
    assert r.status_code == 200, r.text


def chat_dispatch(c, proj, agent, text):
    """ADR 0133: computer binding is selected via a chat/integration/assistant agent."""
    sid = c.post("/api/sessions", json={"cwd": str(proj), "agent": agent}).json()["id"]
    tid = c.post(f"/api/sessions/{sid}/messages", json={"text": text}).json()["task_id"]
    return sid, tid, wait_task(c, tid)


def make_pair(tmp_path, monkeypatch, remote_scripts=None, local_scripts=None):
    isolate_dirs(monkeypatch, tmp_path)
    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir, scripts=remote_scripts or {"m": [sse("remote answer")]})
    ldir = tmp_path / "local"
    ldir.mkdir()
    local = make_state(ldir, scripts=local_scripts or {"m": [sse("local answer")]})
    return remote, local


def test_remote_agenttask_end_to_end_isolation_models_and_warnings(tmp_path, monkeypatch):
    remote, local = make_pair(tmp_path, monkeypatch)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("SECRET_PROJECT_CONTEXT", encoding="utf-8")
    project_agents = proj / ".agents" / "agents"
    write_agent(project_agents, "worker",
                "description: worker\ncomputer: office-pc\nprompt: |\n  YOU_ARE_THE_WORKER\n")
    write_agent(project_agents, "pinned",
                "description: pinned\ncomputer: office-pc\nmodel: {pin: 'fake/missing-model'}\n")
    write_agent(project_agents, "warned",
                "description: warned\ncomputer: office-pc\nskills: [no-such-skill]\nmcp: [no-such-mcp]\n")
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            local_usage_before = local.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"]
            # bound turn runs remotely
            _sid, tid, task = chat_dispatch(c, proj, "worker", "do it")
            assert task["status"] == "succeeded" and task["result"] == "remote answer", task
            meta = json.loads(local.db.get_task(tid)["meta"])
            assert meta["computer_id"] == "office-pc" and meta["computer_hop"] == 0
            assert meta["remote_task_id"] and meta["computer_stats"]["rounds"] >= 1
            assert task["remote_task_id"] == meta["remote_task_id"]
            assert task["computer"]["id"] == "office-pc"
            # remote side: hidden session, visible task, role prompt, no project context
            rt = remote.db.get_task(meta["remote_task_id"])
            assert rt and rt["agent"] == "" and rt["status"] == "succeeded"
            sess = remote.db.get_session(rt["session_id"])
            assert sess["source"] == "computer"
            assert remote.fake.requests
            sys_msg = remote.fake.requests[-1]["messages"][0]["content"]
            assert "YOU_ARE_THE_WORKER" in sys_msg
            assert "SECRET_PROJECT_CONTEXT" not in sys_msg
            assert remote.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"] >= 1
            assert local.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"] == local_usage_before
            # unbound AgentTask stays local and has no computer fields
            r = c.post("/api/tasks", json={"instruction": "local work", "cwd": str(proj)})
            ltid = r.json()["id"]
            ltask = wait_task(c, ltid)
            assert ltask["status"] == "succeeded" and ltask["result"] == "local answer"
            assert ltask["computer"] is None and ltask["remote_task_id"] == ""
            assert local.db.one("SELECT COUNT(*) AS n FROM model_usage")["n"] > local_usage_before
            # pinned model missing on remote -> explicit failure naming model + computer
            _s, _t, ptask = chat_dispatch(c, proj, "pinned", "x")
            assert ptask["status"] == "failed"
            assert "missing-model" in (ptask["error"] or "") and "办公室主机" in (ptask["error"] or "")
            assert ptask["computer_error_code"] == "remote_error"
            # missing skills/MCP do not fail; they come back as warnings
            _s, _t, wtask = chat_dispatch(c, proj, "warned", "x")
            assert wtask["status"] == "succeeded", wtask
            joined = " ".join(wtask["computer_warnings"])
            assert "no-such-skill" in joined and "no-such-mcp" in joined
        # check remote sessions list through a direct API call
        with live_server(remote) as base_again:  # pragma: no cover - second server not needed
            pass
        local.db.close()
    remote.db.close()


def test_remote_sessions_hidden_and_tasks_visible(tmp_path, monkeypatch):
    remote, local = make_pair(tmp_path, monkeypatch)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    write_agent(proj / ".agents" / "agents", "worker", "description: w\ncomputer: office-pc\n")
    local_instance = computers.instance_id(local.db)
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            chat_dispatch(c, proj, "worker", "hello")
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as h:
            sessions = h.get("/api/sessions").json()["items"]
            hidden = remote.db.one("SELECT id FROM sessions WHERE source = 'computer'")
            assert hidden and all(s["id"] != hidden["id"] for s in sessions)
            tasks = h.get("/api/tasks").json()["items"]
            assert tasks and tasks[0]["computer_remote"] is True
            assert tasks[0]["computer"] and tasks[0]["computer"]["source"] == "remote"
            assert tasks[0]["computer"]["origin_instance_id"] == local_instance
        local.db.close()
    remote.db.close()


def test_task_level_computer_binding_and_general_agent_payload(tmp_path, monkeypatch):
    """ADR 0134 revision: AgentTask binds a computer via TaskIn.computer, not an agent YAML."""
    remote, local = make_pair(tmp_path, monkeypatch)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            assert c.post("/api/tasks", json={"instruction": "x", "cwd": str(proj),
                                              "computer": "bad/id"}).status_code == 400
            assert c.post("/api/tasks", json={"instruction": "x", "cwd": str(proj),
                                              "computer": "local"}).status_code == 400
            missing = wait_task(c, c.post("/api/tasks", json={"instruction": "x", "cwd": str(proj),
                                                               "computer": "ghost-pc"}).json()["id"])
            assert missing["status"] == "failed" and missing["computer_error_code"] == "not_found"
            task = wait_task(c, c.post("/api/tasks", json={"instruction": "do it", "cwd": str(proj),
                                                            "computer": "office-pc"}).json()["id"])
            assert task["status"] == "succeeded" and task["result"] == "remote answer", task
            assert task["computer"]["id"] == "office-pc"
            assert local.db.get_task(task["id"])["agent"] == ""
            rt = remote.db.get_task(task["remote_task_id"])
            payload = json.loads(rt["meta"])["computer_payload"]
            assert payload["agent"]["name"] == "" and payload["agent"]["model"]
            assert remote.fake.requests and local.fake.requests == []
        local.db.close()
    remote.db.close()


def test_chat_context_budget_and_assistant_clamp(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    from mrouteagent.agent import _task_meta  # noqa: F401
    from mrouteagent.computers import remote_assembled
    # transcript: only visible user/assistant text, newest-first truncation with notice
    session = {"messages": json.dumps([
        {"role": "user", "content": "old user"},
        {"role": "assistant", "content": ""},  # tool-call-only assistant message is skipped
        {"role": "tool", "content": "tool output"},
        {"role": "user", "content": "recent user"},
        {"role": "assistant", "content": "recent answer"},
    ])}
    ctx = computer_transport.build_context(session, budget=30)
    assert [m["role"] for m in ctx] == ["user", "user", "assistant"]
    assert "省略" in ctx[0]["content"]
    assert ctx[1]["content"] == "recent user" and ctx[2]["content"] == "recent answer"
    # assistant slot clamps the computer binding and warns
    definition = agents.parse("description: spaced\ncomputer: office-pc\nprompt: hi\n", "spaced")
    settings = {"max_steps_chat": 10, "chat_timeout_s": 60, "model_sort_chat": "high",
                "compaction_threshold_chat": 0.8}
    asm = agents.assemble("assistant", definition, ".", settings)
    assert asm["computer"] == "" and asm["keys"]["computer"]["active"] is False
    assert asm["warnings"]
    chat = agents.assemble("chat", definition, ".", settings)
    assert chat["computer"] == "office-pc" and chat["keys"]["computer"]["source"] == "agent"
    # invalid bindings fail at parse time; unknown ids pass parse
    for bad in ('computer: ""', "computer: local", "computer: Bad", "computer: [x]"):
        with pytest.raises(agents.AgentError):
            agents.parse(f"description: x\n{bad}\n", "x")
    assert agents.parse("description: x\ncomputer: unknown-pc\n", "x")["keys"]["computer"] == "unknown-pc"


def test_failures_no_fallback_and_status_writeback(tmp_path, monkeypatch):
    remote, local = make_pair(tmp_path, monkeypatch)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    project_agents = proj / ".agents" / "agents"
    write_agent(project_agents, "ghost", "description: g\ncomputer: ghost-pc\n")
    write_agent(project_agents, "disabled-agent", "description: d\ncomputer: disabled-pc\n")
    write_agent(project_agents, "offline-agent", "description: o\ncomputer: offline-pc\n")
    write_agent(project_agents, "badtoken", "description: b\ncomputer: badtoken-pc\n")
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, "http://127.0.0.1:1", "x", rwork, cid="disabled-pc", name="停用机", enabled=False)
            add_computer(c, "http://127.0.0.1:2", "x", rwork, cid="offline-pc", name="离线机")
            add_computer(c, base, "nat_bad_token_value_123456", rwork, cid="badtoken-pc", name="错令牌机")
            # missing computer
            _s, _t, t = chat_dispatch(c, proj, "ghost", "x")
            assert t["status"] == "failed" and "不存在" in t["error"] and t["computer_error_code"] == "not_found"
            # disabled computer: no network request, error names it
            _s, _t, t = chat_dispatch(c, proj, "disabled-agent", "x")
            assert t["status"] == "failed" and "已停用" in t["error"] and t["computer_error_code"] == "disabled"
            # unreachable: error names the computer; status is written back to offline
            _s, _t, t = chat_dispatch(c, proj, "offline-agent", "x")
            assert t["status"] == "failed" and "离线机" in t["error"]
            assert t["computer_error_code"] in ("unreachable", "timeout")
            items = {i["id"]: i for i in c.get("/api/computers").json()["items"]}
            assert items["offline-pc"]["status"] == "offline"; assert items["offline-pc"]["latency_ms"] is None
            # invalid token: error says auth failed and status unauthorized
            _s, _t, t = chat_dispatch(c, proj, "badtoken", "x")
            assert t["status"] == "failed" and "认证失败" in t["error"]
            items = {i["id"]: i for i in c.get("/api/computers").json()["items"]}
            assert items["badtoken-pc"]["status"] == "unauthorized"
            # none of these fell back to the local FakeLLM
            assert local.fake.requests == []
        local.db.close()
    remote.db.close()


def test_local_cancel_notifies_remote_and_team_remote(tmp_path, monkeypatch):
    # Remote LLM sleeps asynchronously so the task stays running for cancellation.
    isolate_dirs(monkeypatch, tmp_path)
    rdir = tmp_path / "remote"; rdir.mkdir()
    remote = make_state(rdir)

    async def slow_handler(request):
        await asyncio.sleep(5)
        return sse("too late")

    remote.agent.http = httpx.AsyncClient(transport=httpx.MockTransport(slow_handler))
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    write_agent(proj / ".agents" / "agents", "worker", "description: w\ncomputer: office-pc\n")
    write_agent(proj / ".agents" / "agents", "offline", "description: o\ncomputer: offline-pc\n")
    ldir = tmp_path / "local"; ldir.mkdir()
    local = make_state(ldir)
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            add_computer(c, "http://127.0.0.1:1", "x", rwork, cid="offline-pc", name="离线机")
            # start a chat turn bound to the slow remote computer, then cancel it locally
            sid = c.post("/api/sessions", json={"cwd": str(proj), "agent": "worker"}).json()["id"]
            r = c.post(f"/api/sessions/{sid}/messages", json={"text": "slow"}).json()
            tid = r["task_id"]
            wait_for(lambda: json.loads(local.db.get_task(tid)["meta"]).get("remote_task_id"))
            remote_rid = json.loads(local.db.get_task(tid)["meta"])["remote_task_id"]
            c.post(f"/api/tasks/{tid}/cancel")
            t = wait_task(c, tid)
            assert t["status"] == "cancelled"
            wait_for(lambda: (remote.db.get_task(remote_rid) or {}).get("status") == "cancelled")
            # team: bound member runs remotely and gets the team-member <mode> block; offline member fails as notice
            gid = c.post("/api/sessions", json={"cwd": str(proj), "team": True}).json()["id"]
            members = {m["agent"]: m for m in c.get(f"/api/sessions/{gid}/team-members").json()["items"]}
            assert members["worker"]["computer"]["id"] == "office-pc"
            assert members["offline"]["computer"]["id"] == "offline-pc"
            # swap remote backend to a quick answer for the team turn
            remote.agent.http = FakeLLM({"m": [sse("team reply")]}).client()
            r = c.post(f"/api/sessions/{gid}/messages", json={"text": "@worker please"})
            assert r.status_code == 200, r.text
            def worker_reply():
                rows = c.get(f"/api/sessions/{gid}/team-messages").json()["items"]
                return next((x for x in rows if x["kind"] == "reply" and x["speaker"] == "worker"), None)
            row = None
            end = time.time() + 10
            while time.time() < end:
                row = worker_reply()
                if row:
                    break
                time.sleep(0.05)
            assert row and row["computer"] and row["computer"]["id"] == "office-pc"
            # FakeLLM was replaced; check the payload sent in the remote task meta instead
            rt = remote.db.all("SELECT meta FROM tasks ORDER BY created_at DESC LIMIT 1")[0]
            payload = json.loads(rt["meta"])["computer_payload"]
            assert "Mode: team member" in payload["extra_system"] and "</mode>" in payload["extra_system"]
            # offline member: failure notice with the computer name, worker timeline intact
            c.post(f"/api/sessions/{gid}/messages", json={"text": "@offline hello"})
            def offline_notice():
                rows = c.get(f"/api/sessions/{gid}/team-messages").json()["items"]
                return next((x for x in rows if x["kind"] == "notice" and x["speaker"] == "offline"), None)
            note = None
            end = time.time() + 10
            while time.time() < end:
                note = offline_notice()
                if note:
                    break
                time.sleep(0.05)
            assert note and "离线机" in (note["text"] or "")
            assert note["computer"] and note["computer"]["id"] == "offline-pc"
            assert worker_reply() is not None
            items = {i["id"]: i for i in c.get("/api/computers").json()["items"]}
            assert items["offline-pc"]["status"] == "offline"
        local.db.close()
    remote.db.close()


def test_remote_timeout_zero_is_unlimited_not_remote_default(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    rdir = tmp_path / "remote"; rdir.mkdir()
    remote = make_state(rdir)

    async def slow_handler(request):
        await asyncio.sleep(1.2)
        return sse("slow but done")

    remote.agent.http = httpx.AsyncClient(transport=httpx.MockTransport(slow_handler))
    remote.db.set_setting("task_timeout_s", 1)  # remote default would cut it at 1 second
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"; proj.mkdir()
    write_agent(proj / ".agents" / "agents", "unlimited",
                "description: u\ncomputer: office-pc\ntimeout_s: 0\n")
    ldir = tmp_path / "local"; ldir.mkdir()
    local = make_state(ldir)
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            sid = c.post("/api/sessions", json={"cwd": str(proj), "agent": "unlimited"}).json()["id"]
            tid = c.post(f"/api/sessions/{sid}/messages", json={"text": "wait"}).json()["task_id"]
            task = wait_task(c, tid, timeout=15)
            assert task["status"] == "succeeded" and task["result"] == "slow but done", task
            rt = remote.db.get_task(task["remote_task_id"])
            rmeta = json.loads(rt["meta"])
            assert rmeta["computer_deadline"] is None
            assert rt["status"] == "succeeded"
        local.db.close()
    remote.db.close()


def test_appending_messages_to_remote_task_is_refused(tmp_path, monkeypatch):
    from mrouteagent.tasktools import TaskMessageError
    remote, local = make_pair(tmp_path, monkeypatch)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    rwork = tmp_path / "remote-work"
    proj = tmp_path / "proj"; proj.mkdir()
    write_agent(proj / ".agents" / "agents", "worker", "description: w\ncomputer: office-pc\n")
    with live_server(remote) as base:
        admin = {"Authorization": f"Bearer {local.db.new_default_token}"}
        with TestClient(create_app(local), headers=admin) as c:
            add_computer(c, base, rtoken, rwork)
            # ADR 0133: AgentTasks no longer select an agent; create one directly
            # and exercise the bind/computer guard on send_message.
            sid = local.tasks.create_session(str(proj), "panel", "one", "one")
            tid = "rcpt_guard1"
            before = len(remote.db.all("SELECT id FROM tasks"))
            local.db.insert_task(tid, "one", str(proj), "panel", sid, "task",
                                 meta={"computer_id": "office-pc"})
            with pytest.raises(TaskMessageError) as exc:
                local.tasks.send_message(tid, "append me", "panel")
            assert "remote computer" in str(exc.value).lower()
            assert local.db.count_queued_messages(tid) == 0
            time.sleep(0.2)
            assert len(remote.db.all("SELECT id FROM tasks")) == before
        local.db.close()
    remote.db.close()
