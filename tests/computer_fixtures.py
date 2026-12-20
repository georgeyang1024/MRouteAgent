"""Shared helpers for the computer tests (ADR 0130, specs 0130)."""

from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import contextmanager

import uvicorn
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents, skills
from mrouteagent.app import State, create_app

FINAL = ("succeeded", "failed", "over_limit", "cancelled")


@contextmanager
def live_server(state, app=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app or create_app(state), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "the test server did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)


def isolate_dirs(monkeypatch, tmp_path):
    agents_dir = tmp_path / "system-agents"
    skills_dir = tmp_path / "system-skills"
    agents_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(agents_dir))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(skills_dir))
    return agents_dir, skills_dir


def make_state(tmp_path, name="data.db", scripts=None):
    state = State(tmp_path / name)
    add_model(state.db, "m")
    fake = FakeLLM(scripts or {"m": [sse("remote answer")]})
    state.agent.http = fake.client()
    state.fake = fake
    return state


def wait_task(client, task_id, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] in FINAL:
            return task
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish")


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met")


def write_agent(directory, name, text):
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file
