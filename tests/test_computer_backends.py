"""Node-local CLI backends and capability declaration (ADR 0134).

All five adapters are exercised with fake CLI stubs; no claude/codex CLI is
installed on this machine (「仅桩测」).  Credentials in tests are synthetic.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest
from starlette.testclient import TestClient

from computer_fixtures import isolate_dirs, live_server, make_state, wait_task, write_agent
from mrouteagent import computer_backends, computer_transport, computers
from mrouteagent.app import create_app

STUB_PREFIX = """
import json, os, pathlib, sys
out = pathlib.Path.cwd() / "outputs"
out.mkdir(exist_ok=True)
(out / "env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
(out / "argv.json").write_text(json.dumps(sys.argv), encoding="utf-8")
"""


def make_stub(bin_dir, name, body):
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{STUB_PREFIX}{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def stub_env(tmp_path, monkeypatch, *, creds=None):
    """Isolate PATH/HOME and set only synthetic host credentials."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    # Only the stub directory: a real CLI installed on the machine (e.g. an
    # `opencode` on PATH) must not leak into detection.
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("MROUTEAGENT_COMPUTER_BACKENDS", raising=False)
    for key in ("OPENCODE_GO_API_KEY", "OPENCODE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                "NAT_ADMIN_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    for key, value in (creds or {}).items():
        monkeypatch.setenv(key, value)
    return bin_dir


def spec(tmp_path, backend, *, instruction="Reply with only OK", context=None,
         extra_system="", agent_def=None, deadline_s=None, task_id="rcpt_test1"):
    cwd = tmp_path / "work"
    (cwd / "outputs").mkdir(parents=True, exist_ok=True)
    return computer_backends.BackendSpec(
        backend=backend, cwd=str(cwd), inputs_dir=str(cwd / "inputs"),
        outputs_dir=str(cwd / "outputs"), instruction=instruction,
        context=context or [], extra_system=extra_system,
        agent_def=agent_def or {}, deadline_s=deadline_s, task_id=task_id)


def run_sync(coro):
    return asyncio.run(coro)


def env_snapshot(cwd):
    return json.loads((cwd / "outputs" / "env.json").read_text(encoding="utf-8"))


def argv_snapshot(cwd):
    return json.loads((cwd / "outputs" / "argv.json").read_text(encoding="utf-8"))


# -- capability declaration --------------------------------------------------

def test_node_backends_env_allowlist_and_detection(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_GO_API_KEY": "synthetic-go",
                                           "OPENCODE_API_KEY": "synthetic-pi"})
    make_stub(tmp_path / "bin", "dsh", "print('{}')\n")
    make_stub(tmp_path / "bin", "pi", "print('OK')\n")
    make_stub(tmp_path / "bin", "claude", "print('{}')\n")
    make_stub(tmp_path / "bin", "codex", "print('{}')\n")
    assert "codex" not in computer_backends.detected_backends()  # needs credential
    monkeypatch.setenv("CODEX_API_KEY", "synthetic-codex")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:8478/v1")
    assert set(computer_backends.detected_backends()) >= {"dsh", "pi", "claude", "codex"}
    assert computer_backends.node_backends(None) == ["mrouteagent", "dsh", "pi", "claude", "codex"]
    # allowlist restricts declaration, never bypasses detection
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi|opencode|nonexistent")
    assert computer_backends.node_backends(None) == ["mrouteagent", "pi"]
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "opencode")
    assert computer_backends.node_backends(None) == ["mrouteagent"]
    assert computers.P0_BACKENDS(None) == ["mrouteagent"]


# -- five adapters -----------------------------------------------------------

def test_dsh_adapter_ndjson_usage_and_env_isolation(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_GO_API_KEY": "synthetic-go"})
    monkeypatch.setenv("NAT_ADMIN_TOKEN", "must-not-leak")
    make_stub(tmp_path / "bin", "dsh", """
data = sys.stdin.read()
print(json.dumps({"type": "status", "phase": "step_start", "turn": 1, "step": 1}))
print(json.dumps({"type": "tool_call", "name": "bash"}))
print(json.dumps({"type": "status", "phase": "step_end", "turn": 1, "step": 1,
                  "usage": {"inputTokens": 120, "outputTokens": 7}}))
print(json.dumps({"type": "final", "text": "DSH:" + data.strip()}))
""")
    req = spec(tmp_path, "dsh", instruction="Reply with only OK",
               context=[{"role": "user", "content": "earlier"}],
               extra_system="<agent_team>team</agent_team>",
               agent_def={"prompt": "role text"})
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result.startswith("DSH:<角色与规则>") and "Reply with only OK" in res.result
    assert req.outputs_dir in res.result and "<computer_environment>" in res.result
    assert res.stats == {"rounds": 1, "tool_calls": 1, "prompt_tokens": 120, "completion_tokens": 7}
    argv = argv_snapshot(tmp_path / "work")
    assert argv[1:3] == ["--profile", "headless"] and argv.count("headless") == 1
    assert argv[-2:] == ["--json", "-"]  # instruction passed via stdin
    env = env_snapshot(tmp_path / "work")
    assert env["OPENCODE_GO_API_KEY"] == "synthetic-go"
    assert "OPENCODE_API_KEY" not in env and "NAT_ADMIN_TOKEN" not in env
    assert "PATH" in env and "HOME" in env


def test_pi_adapter_system_prompt_and_env_isolation(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_API_KEY": "synthetic-pi",
                                           "OPENCODE_GO_API_KEY": "synthetic-go"})
    make_stub(tmp_path / "bin", "pi", "print('PI:' + sys.argv[-1])\n")
    req = spec(tmp_path, "pi", instruction="do it", extra_system="<agent_team>T</agent_team>",
               agent_def={"prompt": "role", "model": {"pin": "opencode-go/glm-5.3-flash"}},
               context=[{"role": "assistant", "content": "prev"}])
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result.startswith("PI:<历史对话>") and "do it" in res.result
    assert req.outputs_dir in res.result
    assert res.stats == {"rounds": 1, "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    argv = argv_snapshot(tmp_path / "work")
    assert "--no-session" in argv and "--append-system-prompt" in argv
    assert "--provider" in argv and argv[argv.index("--model") + 1] == "glm-5.3-flash"
    system = argv[argv.index("--append-system-prompt") + 1]
    assert "role" in system and "<agent_team>T</agent_team>" in system
    assert "历史对话" in argv[argv.index("-p") + 1]
    env = env_snapshot(tmp_path / "work")
    assert env["OPENCODE_API_KEY"] == "synthetic-pi"
    assert "OPENCODE_GO_API_KEY" not in env


def test_opencode_adapter_ndjson_tokens(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_API_KEY": "synthetic-pi"})
    make_stub(tmp_path / "bin", "opencode", """
print(json.dumps({"type": "text", "part": {"type": "text", "text": "OPEN:"}}))
print(json.dumps({"type": "tool_use", "part": {"type": "tool-invocation"}}))
print(json.dumps({"type": "text", "part": {"type": "text", "text": "CODE"}}))
print(json.dumps({"type": "step_finish", "part": {"type": "step-finish",
    "tokens": {"input": 42, "output": 5}}}))
""")
    req = spec(tmp_path, "opencode")
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result == "OPEN:CODE"
    assert res.stats == {"rounds": 1, "tool_calls": 1, "prompt_tokens": 42, "completion_tokens": 5}
    argv = argv_snapshot(tmp_path / "work")
    assert argv[1:4] == ["run", "--format", "json"] and "--" in argv
    assert argv[argv.index("--") + 1].startswith("Reply with only OK")
    assert req.outputs_dir in argv[argv.index("--") + 1]
    assert "OPENCODE_API_KEY" not in env_snapshot(tmp_path / "work")


def test_claude_adapter_json_only_stub(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"ANTHROPIC_API_KEY": "synthetic-claude",
                                           "OPENCODE_API_KEY": "synthetic-pi"})
    make_stub(tmp_path / "bin", "claude", """
print(json.dumps({"result": "CLAUDE OK", "num_turns": 2,
                  "usage": {"input_tokens": 33, "output_tokens": 4}}))
""")
    req = spec(tmp_path, "claude", agent_def={"prompt": "role"})
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result == "CLAUDE OK"
    assert res.stats == {"rounds": 2, "tool_calls": 0, "prompt_tokens": 33, "completion_tokens": 4}
    assert "--append-system-prompt" in argv_snapshot(tmp_path / "work")
    env = env_snapshot(tmp_path / "work")
    assert env["ANTHROPIC_API_KEY"] == "synthetic-claude" and "OPENCODE_API_KEY" not in env


def test_codex_adapter_ndjson_only_stub(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"CODEX_API_KEY": "synthetic-codex",
                                           "OPENAI_BASE_URL": "http://127.0.0.1:8478/v1",
                                           "OPENCODE_API_KEY": "synthetic-pi"})
    make_stub(tmp_path / "bin", "codex", """
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "CODEX OK"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}))
""")
    req = spec(tmp_path, "codex")
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result == "CODEX OK"
    assert res.stats == {"rounds": 1, "tool_calls": 0, "prompt_tokens": 10, "completion_tokens": 2}
    argv = argv_snapshot(tmp_path / "work")
    assert argv[1:4] == ["exec", "--json", "--skip-git-repo-check"]
    assert "--sandbox" in argv and argv[argv.index("--sandbox") + 1] == "workspace-write"
    assert "--ephemeral" in argv and 'approval_policy="never"' in argv
    env = env_snapshot(tmp_path / "work")
    assert env["CODEX_API_KEY"] == "synthetic-codex"
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:8478/v1"
    assert "OPENCODE_API_KEY" not in env and "OPENAI_API_KEY" not in env


def test_codex_requires_matching_base_url(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"CODEX_API_KEY": "synthetic-codex"})
    monkeypatch.setattr(computer_backends, "_hermes_bridge", lambda: ("", ""))
    make_stub(tmp_path / "bin", "codex", "print('{}')\n")
    assert "codex" not in computer_backends.detected_backends()
    env = computer_backends._child_env("codex")
    assert "CODEX_API_KEY" not in env and "OPENAI_BASE_URL" not in env
    # base_url falls back to the local hermes bridge when env does not set it
    monkeypatch.setattr(computer_backends, "_hermes_bridge",
                        lambda: ("http://127.0.0.1:8478/v1", "synthetic-bridge"))
    computer_backends._DETECT_CACHE.clear()
    assert "codex" in computer_backends.detected_backends()
    env = computer_backends._child_env("codex")
    assert env["CODEX_API_KEY"] == "synthetic-codex"
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:8478/v1"


def test_codex_auth_json_credential_and_codex_home(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "from-auth-json"}), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:8478/v1")
    make_stub(tmp_path / "bin", "codex", "print('{}')\n")
    assert "codex" in computer_backends.detected_backends()
    env = computer_backends._child_env("codex")
    assert env["CODEX_API_KEY"] == "from-auth-json" and env["CODEX_HOME"] == str(home)


# -- failure, timeout, cancellation ------------------------------------------

def test_nonzero_exit_sanitizes_secret_in_error(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    make_stub(tmp_path / "bin", "pi", """
sys.stderr.write("failed with sk_live_1234567890abcdef1234 and Bearer oc_sk_9876543210fedcba\\n")
sys.exit(2)
""")
    res = run_sync(computer_backends.run(spec(tmp_path, "pi"), {}))
    assert not res.ok and res.error_code == "remote_error"
    assert "sk_live_1234567890abcdef1234" not in res.error
    assert "oc_sk_9876543210fedcba" not in res.error
    assert len(res.error) <= 300


def test_timeout_kills_process_group(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    make_stub(tmp_path / "bin", "pi", "import time; time.sleep(10); print('late')\n")
    t0 = time.monotonic()
    res = run_sync(computer_backends.run(spec(tmp_path, "pi", deadline_s=0.4, task_id="rcpt_to"), {}))
    assert not res.ok and res.error_code == "timeout"
    assert time.monotonic() - t0 < 5


def test_cancel_kills_process_group_and_clears_registry(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    make_stub(tmp_path / "bin", "pi", "import time; time.sleep(10); print('late')\n")
    registry = {}
    req = spec(tmp_path, "pi", task_id="rcpt_cancel")

    async def scenario():
        task = asyncio.create_task(computer_backends.run(req, registry))
        while req.task_id not in registry:
            await asyncio.sleep(0.02)
        task.cancel()  # mirrors TaskManager.cancel -> runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert registry == {}
        # explicit cancel() is idempotent and kills a running group
        assert computer_backends.cancel(req.task_id, registry) is False
        task2 = asyncio.create_task(computer_backends.run(req, registry))
        while req.task_id not in registry:
            await asyncio.sleep(0.02)
        assert computer_backends.cancel(req.task_id, registry) is True
        res = await task2
        assert not res.ok and res.error_code == "remote_error"
        assert registry == {}

    run_sync(scenario())


def test_environment_note_is_appended_once(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    req = spec(tmp_path, "pi", instruction="write answer.txt")
    prompt, _ = computer_backends._compose_prompt(req, system_flag=True)
    assert req.outputs_dir in prompt and "<computer_environment>" in prompt
    req2 = spec(tmp_path, "pi", instruction="write answer.txt\n\n<computer_environment>custom</computer_environment>")
    prompt2, _ = computer_backends._compose_prompt(req2, system_flag=True)
    assert prompt2.count("<computer_environment>") == 1


def test_safe_proxy_preserves_ipv6_brackets():
    assert computer_backends._safe_proxy("http://user:pass@[::1]:7890") == "http://[::1]:7890"
    assert computer_backends._safe_proxy("http://127.0.0.1:7890") == "http://127.0.0.1:7890"


def test_unsupported_backend_and_unknown_env(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch)
    res = run_sync(computer_backends.run(spec(tmp_path, "unknown"), {}))
    assert not res.ok and res.error_code == "unsupported"
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi")
    assert computer_backends.node_backends(None) == ["mrouteagent"]  # not installed


# -- integration: /computer/tasks with a CLI backend -------------------------

def test_submit_backend_adapter_end_to_end(tmp_path, monkeypatch):
    """Submit to a node declaring `pi`, verify tasks-table stats, outputs and cancel."""
    isolate_dirs(monkeypatch, tmp_path)
    bin_dir = stub_env(tmp_path, monkeypatch, creds={"OPENCODE_API_KEY": "synthetic-pi"})
    make_stub(bin_dir, "pi", """
(out / "answer.txt").write_text("adapter output", encoding="utf-8")
print("CLIENT:" + sys.argv[-1])
""")
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "pi")
    rdir = tmp_path / "remote"; rdir.mkdir()
    remote = make_state(rdir)
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "remote-work"
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            # test_connection uses hello.backends
            from mrouteagent import computers as computers_mod
            ok = run_sync(computers_mod.test_connection(
                state.db, url=base, token=rtoken, workdir=str(workdir), backend="pi"))
            assert ok["ok"] is True and "pi" in ok["backends"]
            bad = run_sync(computers_mod.test_connection(
                state.db, url=base, token=rtoken, workdir=str(workdir), backend="dsh"))
            assert bad["ok"] is False and bad["code"] == "incompatible"
            assert c.get("/api/computer-backends", headers={"Authorization": ""}).status_code == 401
            assert c.get("/api/computer-backends").json()["backends"] == ["mrouteagent", "pi"]

            rid = "rcpt_cli1"
            payload = {
                "idempotency_key": rid, "origin_task_id": "t1", "origin_session_id": "",
                "mode": "task", "backend": "pi", "origin_instance_id": "other-instance",
                "origin_computer_id": "local-pi", "origin_computer_name": "本机 Pi",
                "workdir": str(workdir), "instruction": "Reply with only OK",
                "context": [], "extra_system": "", "agent": {"prompt": "", "model": {}},
                "inputs": [], "deadline_s": 30, "computer_hop": 0, "visited": [],
            }
            with TestClient(create_app(remote), headers={"Authorization": f"Bearer {rtoken}"}) as rc:
                r = rc.post("/api/computer/tasks", json=payload)
                assert r.status_code == 200 and r.json()["remote_task_id"].startswith("rcpt_"), r.text
                remote_id = r.json()["remote_task_id"]
                deadline = time.time() + 15
                while time.time() < deadline:
                    status = rc.get(f"/api/computer/tasks/{remote_id}").json()
                    if status["status"] in ("succeeded", "failed", "over_limit", "cancelled"):
                        break
                    time.sleep(0.05)
                assert status["status"] == "succeeded", status
                assert status["result"].startswith("CLIENT:Reply with only OK")
                assert status["stats"]["rounds"] == 1
                assert status["outputs"] and status["outputs"][0]["name"] == "answer.txt"
                assert rc.get(f"/api/computer/tasks/{remote_id}/outputs/answer.txt").content == b"adapter output"
                assert rc.post(f"/api/computer/tasks/{remote_id}/release").status_code == 200
                # incompatible backend on submit
                r2 = rc.post("/api/computer/tasks", json={**payload, "idempotency_key": "rcpt_cli2",
                                                          "backend": "dsh"})
                assert r2.status_code == 400 and r2.json()["code"] == "incompatible"
        state.db.close()
    remote.db.close()


# -- computer record model choice (ADR 0135) ---------------------------------

def test_dsh_model_override_patch_is_passed(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_GO_API_KEY": "synthetic-go"})
    make_stub(tmp_path / "bin", "dsh", """
patches = []
for i, arg in enumerate(sys.argv):
    if arg == "--patch" and i + 1 < len(sys.argv):
        patches.append(open(sys.argv[i + 1], encoding="utf-8").read())
(out / "patches.json").write_text(json.dumps(patches))
print(json.dumps({"type": "final", "text": "DSH OK"}))
""")
    req = spec(tmp_path, "dsh")
    req.model = "opencode-go/deepseek-v4-flash"
    res = run_sync(computer_backends.run(req, {}))
    assert res.ok and res.result == "DSH OK"
    patches = json.loads((tmp_path / "work" / "outputs" / "patches.json").read_text(encoding="utf-8"))
    assert len(patches) == 1
    assert "agent-default-model" in patches[0]
    assert "provider: opencode-go" in patches[0] and "model: deepseek-v4-flash" in patches[0]


def test_pi_opencode_codex_use_computer_record_model(tmp_path, monkeypatch):
    stub_env(tmp_path, monkeypatch, creds={"OPENCODE_API_KEY": "synthetic-pi",
                                           "CODEX_API_KEY": "synthetic-codex",
                                           "OPENAI_BASE_URL": "http://127.0.0.1:8478/v1"})
    make_stub(tmp_path / "bin", "pi", "print('PI OK')\n")
    req = spec(tmp_path / "pi", "pi")
    req.model = "opencode-go/hy4-flash"
    assert run_sync(computer_backends.run(req, {})).ok
    argv = argv_snapshot(tmp_path / "pi" / "work")
    assert argv[argv.index("--provider") + 1] == "opencode-go"
    assert argv[argv.index("--model") + 1] == "hy4-flash"

    make_stub(tmp_path / "bin", "opencode", """
print(json.dumps({"type": "text", "part": {"type": "text", "text": "OC OK"}}))
print(json.dumps({"type": "step_finish", "part": {"type": "step-finish", "tokens": {"input": 1, "output": 1}}}))
""")
    req2 = spec(tmp_path / "oc", "opencode")
    req2.model = "opencode-go/glm-5.3-flash"
    assert run_sync(computer_backends.run(req2, {})).ok
    argv = argv_snapshot(tmp_path / "oc" / "work")
    assert argv[argv.index("--model") + 1] == "opencode-go/glm-5.3-flash"

    make_stub(tmp_path / "bin", "codex", """
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "CODEX OK"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
""")
    req3 = spec(tmp_path / "cx", "codex")
    req3.model = "glm-5.3-flash"
    assert run_sync(computer_backends.run(req3, {})).ok
    argv = argv_snapshot(tmp_path / "cx" / "work")
    assert argv[argv.index("--model") + 1] == "glm-5.3-flash"


def test_list_models_per_backend(tmp_path, monkeypatch):
    bin_dir = stub_env(tmp_path, monkeypatch, creds={"OPENCODE_API_KEY": "synthetic-pi",
                                                     "OPENCODE_GO_API_KEY": "synthetic-go",
                                                     "CODEX_API_KEY": "synthetic-codex",
                                                     "OPENAI_BASE_URL": "http://127.0.0.1:8478/v1"})
    make_stub(bin_dir, "pi", """
if "--list-models" in sys.argv:
    print("provider     model                        context  max-out  thinking  images")
    print("lmstudio     Qwen3.8-27B-GGUF             256K     16.4K    yes       no    ")
    print("opencode-go  glm-5.3-flash               1M       131.1K   yes       yes   ")
""")
    make_stub(bin_dir, "opencode", """
if sys.argv[1:2] == ["models"]:
    print("opencode-go/glm-5.3-flash")
    print("opencode-go/hy4-flash")
""")
    patch = tmp_path / ".dsh" / "profiles" / "dsh-tui" / "cordis.patch.yml"
    patch.parent.mkdir(parents=True)
    patch.write_text(
        "- id: plugin-manager\n  disabled: !!js '!ctx.get(\"profileContext\")'\n"
        "- id: llm-pi-ai\n  config:\n    providers:\n      opencode-go:\n        models:\n"
        "          - id: glm-5.3-flash\n          - id: deepseek-v4-flash\n", encoding="utf-8")
    assert run_sync(computer_backends.list_models("dsh")) == [
        "opencode-go/glm-5.3-flash", "opencode-go/deepseek-v4-flash"]
    assert run_sync(computer_backends.list_models("pi")) == [
        "lmstudio/Qwen3.8-27B-GGUF", "opencode-go/glm-5.3-flash"]
    assert run_sync(computer_backends.list_models("opencode")) == [
        "opencode-go/glm-5.3-flash", "opencode-go/hy4-flash"]
    assert run_sync(computer_backends.list_models("claude")) == []

    import httpx

    def handler(request):
        assert str(request.url) == "http://127.0.0.1:8478/v1/models"
        assert request.headers.get("authorization") == "Bearer synthetic-codex"
        return httpx.Response(200, json={"data": [{"id": "glm-5.3-flash"}, {"id": "deepseek-v4-flash"}]})

    async def codex_models():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await computer_backends._codex_models(client)
        finally:
            await client.aclose()

    assert run_sync(codex_models()) == ["glm-5.3-flash", "deepseek-v4-flash"]

    from conftest import add_model
    from mrouteagent.app import State
    state = State(tmp_path / "mra.db")
    add_model(state.db, "m1")
    add_model(state.db, "m2", enabled=False)
    assert run_sync(computer_backends.list_models("mrouteagent", state.db)) == ["fake/m1"]
    state.db.close()
