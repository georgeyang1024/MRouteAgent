"""Computer file channel, workspaces and cleanup (AC11)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

import httpx
import pytest
from starlette.testclient import TestClient

from computer_fixtures import isolate_dirs, live_server, make_state, wait_task, write_agent
from conftest import sse
from mrouteagent import computer_transport, computers
from mrouteagent.app import create_app


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _add_computer(client, base, token, workdir, cid="office-pc"):
    r = client.post("/api/computers", json={"id": cid, "name": "办公室主机", "url": base,
                                            "token": token, "workdir": str(workdir)})
    assert r.status_code == 200, r.text


def test_input_upload_output_fetch_and_local_rewrite(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    observed = {}

    def step(body):
        user = body["messages"][-1]["content"]
        ref = re.search(r"\[文件 ([^\]]+)\]", user)
        out = re.search(r"outputs directory: (.+)", user)
        if ref:
            with open(ref.group(1), "rb") as f:
                observed["input"] = f.read()
        if out:
            from pathlib import Path
            target = Path(out.group(1).strip()) / "out.bin"
            target.write_bytes(b"\x00\xffOK")
        return sse("done")

    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir, scripts={"m": [step]})
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "remote-work"
    local_in = tmp_path / "input.txt"
    local_in.write_bytes(b"hello input\x00")
    proj = tmp_path / "proj"
    proj.mkdir()
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        agents_dir = tmp_path / "system-agents"
        from mrouteagent import agents as agents_mod
        monkeypatch.setattr(agents_mod, "SYSTEM_AGENTS_ROOT", str(agents_dir))
        write_agent(agents_dir, "worker", "description: w\ncomputer: office-pc\n")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            _add_computer(c, base, rtoken, workdir)
            instruction = f"read [文件 {local_in}]"
            r = c.post("/api/tasks", json={"instruction": instruction, "cwd": str(proj), "agent": "worker"})
            assert r.status_code == 200, r.text
            tid = r.json()["id"]
            task = wait_task(c, tid)
            assert task["status"] == "succeeded", task
            assert observed.get("input") == b"hello input\x00"
            assert task["computer_outputs"] and task["computer_outputs"][0]["name"] == "out.bin"
            assert task["computer_outputs"][0]["size"] == 4
            assert task["computer_outputs"][0]["sha256"] == _sha(b"\x00\xffOK")
            local_file = (pathlib_path(state.db.path) / "computer-outputs" / "office-pc" / tid / "out.bin")
            assert local_file.read_bytes() == b"\x00\xffOK"
            # the stored instruction is untouched (rewrite only in what was sent)
            assert state.db.get_task(tid)["instruction"] == instruction
            # download URL works; traversal is rejected
            url = task["computer_outputs"][0]["url"]
            assert c.get(url).content == b"\x00\xffOK"
            assert c.get(f"/api/tasks/{tid}/computer-outputs/..%2Fsecret").status_code in (400, 404)
            # one-shot task workspace was released
            assert not (workdir / "tasks" / tid).exists()
            # missing input file fails before any remote task is created
            before = len(remote.db.all("SELECT id FROM tasks"))
            r = c.post("/api/tasks", json={"instruction": "read [文件 /no/such/file.txt]",
                                           "cwd": str(proj), "agent": "worker"})
            bad = wait_task(c, r.json()["id"])
            assert bad["status"] == "failed" and "file.txt" in (bad["error"] or "")
            assert len(remote.db.all("SELECT id FROM tasks")) == before
        state.db.close()
    remote.db.close()


def pathlib_path(db_path):
    from pathlib import Path
    return Path(db_path).parent


def test_prepare_inputs_rules_and_scan_outputs(tmp_path, monkeypatch):
    paths = {"inputs_dir": "/remote/in", "outputs_dir": "/remote/out", "cwd": "/remote", "session_root": "/remote"}
    a = tmp_path / "a" / "same.txt"
    b = tmp_path / "b" / "same.txt"
    a.parent.mkdir(parents=True)
    b.parent.mkdir(parents=True)
    a.write_text("A", encoding="utf-8")
    b.write_text("B", encoding="utf-8")
    manifest, rewritten, uploads = computer_transport.prepare_inputs(
        {"attachments": "[]"}, f"one [文件 {a}] two [文件 {b}] again [文件 {a}]", paths)
    assert [m["name"] for m in manifest] == ["same.txt", "same-2.txt"]
    assert "/remote/in/same.txt" in rewritten and "/remote/in/same-2.txt" in rewritten
    assert len(uploads) == 2
    # attachments are refused
    with pytest.raises(computer_transport.ComputerError) as exc:
        computer_transport.prepare_inputs({"attachments": json.dumps(["img1"])}, "hi", paths)
    assert exc.value.code == "bad_request" and "图片" in exc.value.message
    # directories and symlinks are refused
    with pytest.raises(computer_transport.ComputerError) as exc:
        computer_transport.prepare_inputs({}, f"[文件 {tmp_path}]", paths)
    assert exc.value.code == "bad_path"
    link = tmp_path / "link.txt"
    try:
        os.symlink(a, link)
    except (OSError, NotImplementedError):
        link = None
    if link is not None:
        with pytest.raises(computer_transport.ComputerError) as exc:
            computer_transport.prepare_inputs({}, f"[文件 {link}]", paths)
        assert exc.value.code == "bad_path"
    # a symlinked parent directory is refused too (any component)
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    (real_dir / "inside.txt").write_text("x", encoding="utf-8")
    dir_link = tmp_path / "dir-link"
    try:
        os.symlink(real_dir, dir_link, target_is_directory=True)
    except (OSError, NotImplementedError):
        dir_link = None
    if dir_link is not None:
        with pytest.raises(computer_transport.ComputerError) as exc:
            computer_transport.prepare_inputs({}, f"[文件 {dir_link / 'inside.txt'}]", paths)
        assert exc.value.code == "bad_path"
    # size limit
    monkeypatch.setattr(computer_transport, "MAX_INPUT_BYTES", 0)
    with pytest.raises(computer_transport.ComputerError) as exc:
        computer_transport.prepare_inputs({}, f"[文件 {a}]", paths)
    assert exc.value.code == "too_large"
    monkeypatch.undo()

    # output scanning: nested name, sha256, symlink and limit rejections
    out = tmp_path / "outputs"
    (out / "sub").mkdir(parents=True)
    (out / "x.txt").write_bytes(b"x")
    (out / "sub" / "y.bin").write_bytes(b"\x00\xff")
    items = computer_transport.scan_outputs(str(out))
    assert [i["name"] for i in items] == ["sub/y.bin", "x.txt"]
    assert items[0]["sha256"] == _sha(b"\x00\xff")
    if link is not None:
        os.symlink(out / "x.txt", out / "evil.txt")
        with pytest.raises(computer_transport.ComputerError) as exc:
            computer_transport.scan_outputs(str(out))
        assert exc.value.code == "bad_path"
        (out / "evil.txt").unlink()
    monkeypatch.setattr(computer_transport, "MAX_OUTPUT_FILES", 1)
    with pytest.raises(computer_transport.ComputerError) as exc:
        computer_transport.scan_outputs(str(out))
    assert exc.value.code == "too_large"
    monkeypatch.undo()
    # safe relative path helper
    for bad in ("../x", "/abs", "a//b", "a/./b", "a\\..\\b", ""):
        with pytest.raises(ValueError):
            computers.safe_relative_path(bad)


def test_chat_remote_context_session_workspace_and_compact(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    calls = []

    def step(body):
        from pathlib import Path
        system = body["messages"][0]["content"]
        user = body["messages"][-1]["content"]
        wd = re.search(r"Working directory: (.+)", system)
        out = re.search(r"outputs directory: (.+)", user)
        calls.append({"messages": body["messages"], "user": user})
        if wd:
            Path(wd.group(1).strip()).mkdir(parents=True, exist_ok=True)
            (Path(wd.group(1).strip()) / "persist.txt").write_text("kept", encoding="utf-8")
        if out:
            Path(out.group(1).strip()).mkdir(parents=True, exist_ok=True)
            (Path(out.group(1).strip()) / f"turn{len(calls)}.txt").write_text(f"out{len(calls)}", encoding="utf-8")
        return sse(f"reply {len(calls)}")

    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir, scripts={"m": [step]})
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "remote-work"
    proj = tmp_path / "proj"
    proj.mkdir()
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        agents_dir = tmp_path / "system-agents"
        from mrouteagent import agents as agents_mod
        monkeypatch.setattr(agents_mod, "SYSTEM_AGENTS_ROOT", str(agents_dir))
        write_agent(agents_dir, "worker", "description: w\ncomputer: office-pc\n")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            _add_computer(c, base, rtoken, workdir)
            r = c.post("/api/sessions", json={"cwd": str(proj), "agent": "worker"})
            assert r.status_code == 200, r.text
            sid = r.json()["id"]
            r1 = c.post(f"/api/sessions/{sid}/messages", json={"text": "first"}).json()["task_id"]
            t1 = wait_task(c, r1)
            assert t1["status"] == "succeeded" and t1["result"] == "reply 1", t1
            r2 = c.post(f"/api/sessions/{sid}/messages", json={"text": "second"}).json()["task_id"]
            t2 = wait_task(c, r2)
            assert t2["status"] == "succeeded" and t2["result"] == "reply 2", t2
            # second turn sees the first turn's visible text as context
            second_msgs = calls[1]["messages"]
            texts = [m.get("content") for m in second_msgs]
            assert any("first" in str(x) for x in texts)
            assert any("reply 1" in str(x) for x in texts)
            # local history holds user + final reply for both turns
            hist = json.loads(state.db.get_session(sid)["messages"])
            assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
            assert hist[1]["content"] == "reply 1" and hist[3]["content"] == "reply 2"
            # session workspace keeps files across turns; turn outputs were returned then released
            local_instance = computers.instance_id(state.db)
            session_root = workdir / "sessions" / local_instance / sid
            assert (session_root / "persist.txt").read_text(encoding="utf-8") == "kept"
            assert not (session_root / "turns" / r1).exists()
            assert t1["computer_outputs"][0]["name"] == "turn1.txt"
            assert t2["computer_outputs"][0]["name"] == "turn2.txt"
            # compact never leaves this machine
            before = len(remote.db.all("SELECT id FROM tasks"))
            r = c.post(f"/api/sessions/{sid}/compact", json={"instructions": ""})
            # compact may fail for another reason (no history?) but must not create a remote task
            time.sleep(0.3)
            assert len(remote.db.all("SELECT id FROM tasks")) == before
        state.db.close()
    remote.db.close()


def test_upload_input_checksum_and_undeclared(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    remote = make_state(tmp_path / "remote") if False else None
    rdir = tmp_path / "remote"
    rdir.mkdir()
    remote = make_state(rdir)
    token = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "work"
    instance = "b" * 32
    payload = {
        "idempotency_key": "rcpt_inputs", "origin_instance_id": instance,
        "origin_task_id": "rcpt_inputs", "origin_session_id": "", "mode": "task",
        "backend": "mrouteagent", "workdir": str(workdir), "instruction": "hi",
        "context": [], "extra_system": "",
        "agent": {"name": "w", "display_name": "w", "prompt": "", "switches": {},
                  "model": {"auto": "low"}, "tools_allow": [], "tools_deny": [],
                  "skills": None, "mcp": None, "max_steps": 3, "timeout_s": 5,
                  "compaction_threshold": 0.85},
        "inputs": [{"name": "a.txt", "size": 1, "sha256": _sha(b"x")}],
        "deadline_s": 5, "computer_hop": 0, "visited": [],
    }
    with live_server(remote) as base:
        with httpx.Client(base_url=base, timeout=10, trust_env=False) as h:
            hdr = {"Authorization": f"Bearer {token}"}
            rid = h.post("/api/computer/tasks", json=payload, headers=hdr).json()["remote_task_id"]
            assert h.get(f"/api/computer/tasks/{rid}", headers=hdr).json()["status"] == "queued"
            # undeclared name
            r = h.put(f"/api/computer/tasks/{rid}/inputs/other.txt", content=b"x",
                      headers={**hdr, "X-Content-Sha256": _sha(b"x")})
            assert r.status_code == 400 and r.json()["code"] == "bad_path"
            # wrong data -> checksum
            r = h.put(f"/api/computer/tasks/{rid}/inputs/a.txt", content=b"y",
                      headers={**hdr, "X-Content-Sha256": _sha(b"y")})
            assert r.status_code == 400 and r.json()["code"] == "checksum"
            # wrong header -> checksum
            r = h.put(f"/api/computer/tasks/{rid}/inputs/a.txt", content=b"x",
                      headers={**hdr, "X-Content-Sha256": _sha(b"z")})
            assert r.status_code == 400 and r.json()["code"] == "checksum"
            # correct upload -> queued -> runs
            r = h.put(f"/api/computer/tasks/{rid}/inputs/a.txt", content=b"x",
                      headers={**hdr, "X-Content-Sha256": _sha(b"x")})
            assert r.status_code == 200 and r.json()["pending"] == []
            end = time.time() + 10
            while time.time() < end:
                st = h.get(f"/api/computer/tasks/{rid}", headers=hdr).json()
                if st["status"] in ("succeeded", "failed", "cancelled", "over_limit"):
                    break
                time.sleep(0.05)
            assert st["status"] == "succeeded", st
    remote.db.close()


def test_output_fetch_failure_keeps_remote_workspace(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)

    def step(body):
        from pathlib import Path
        user = body["messages"][-1]["content"]
        out = re.search(r"outputs directory: (.+)", user)
        if out:
            Path(out.group(1).strip()).mkdir(parents=True, exist_ok=True)
            (Path(out.group(1).strip()) / "out.txt").write_bytes(b"good bytes")
        return sse("done")

    rdir = tmp_path / "remote"; rdir.mkdir()
    remote = make_state(rdir, scripts={"m": [step]})
    rtoken = remote.db.create_token("pc", computer=True)["token"]
    workdir = tmp_path / "remote-work"
    proj = tmp_path / "proj"; proj.mkdir()
    from mrouteagent import agents as agents_mod, computer_transport
    monkeypatch.setattr(agents_mod, "SYSTEM_AGENTS_ROOT", str(tmp_path / "system-agents"))
    write_agent(tmp_path / "system-agents", "worker", "description: w\ncomputer: office-pc\n")

    async def corrupt_download(self, remote_task_id, name):
        return b"corrupt"

    monkeypatch.setattr(computer_transport.ComputerClient, "download_output", corrupt_download)
    with live_server(remote) as base:
        state = make_state(tmp_path / "local")
        admin = {"Authorization": f"Bearer {state.db.new_default_token}"}
        with TestClient(create_app(state), headers=admin) as c:
            _add_computer(c, base, rtoken, workdir)
            r = c.post("/api/tasks", json={"instruction": "write out", "cwd": str(proj), "agent": "worker"})
            tid = r.json()["id"]
            task = wait_task(c, tid)
            assert task["status"] == "failed"
            assert task["computer_error_code"] == "checksum"
            assert "out.txt" in (task["error"] or "") and "校验" in (task["error"] or "")
            # the unique remote output copy must NOT have been released/deleted
            kept = workdir / "tasks" / tid / "outputs" / "out.txt"
            assert kept.exists() and kept.read_bytes() == b"good bytes"
            rt = remote.db.get_task(task["remote_task_id"])
            rmeta = json.loads(rt["meta"])
            assert rmeta.get("computer_released") is False
            assert not (pathlib_path(state.db.path) / "computer-outputs" / "office-pc" / tid / "out.txt").exists()
        state.db.close()
    remote.db.close()


def test_task_output_dir_requires_valid_task_id(tmp_path, monkeypatch):
    isolate_dirs(monkeypatch, tmp_path)
    state = make_state(tmp_path)
    from mrouteagent import computers
    for bad in ("", ".", "..", "abc/def", "abc\ndef", "../x"):
        with pytest.raises(ValueError):
            computers.task_output_dir(state.db, "office-pc", bad)
    assert computers.task_output_dir(state.db, "office-pc", "rcpt_abc-1.2")
    state.db.close()
