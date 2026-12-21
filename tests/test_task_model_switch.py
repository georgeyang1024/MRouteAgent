"""ADR 0132: a running AgentTask can be switched to another model by a person.

Covers the API (queued/running only, validates the model, pins the session),
the live loop (cancels an in-flight call, wakes a slot wait or a retry backoff,
emits a manual model_selected event) and that the old model is not failed or
cooled down by a switch.
"""

from __future__ import annotations

import asyncio
import json
import random
import time

import pytest
from starlette.testclient import TestClient

from conftest import add_model
from mrouteagent import llm
from mrouteagent.agent import Agent, _ManualModelSwitch  # noqa: F401 (imported for clarity of failures)
from mrouteagent.app import State, create_app
from mrouteagent.scheduler import Scheduler


def make_agent(db):
    return Agent(db, Scheduler(db, random.Random(0)), None, None)


def response(model, text="done"):
    return {
        "message": {"role": "assistant", "content": text, "_model_id": model["id"]},
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "finish_reason": "stop",
        "timing": {"ttft_ms": 1, "gen_ms": 10, "out_tokens": 5, "tokens_per_s": 500, "estimated": False},
        "id": "",
    }


def task_for(db, tmp_path, model_id=0):
    db.insert_session("s_task", str(tmp_path), "panel", "panel task", options="{}")
    if model_id:
        db.update_session("s_task", model_id=model_id)
    db.insert_task("t_task", "do it", str(tmp_path), "panel", "s_task", "task")
    return db.get_task("t_task")


async def wait_for_event(events, kind, timeout=2.0):
    for _ in range(int(timeout / 0.01)):
        if any(t == kind for t, _ in events):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"event {kind} not seen; got {[t for t, _ in events]}")


async def test_switch_cancels_an_in_flight_model_call(db, tmp_path, monkeypatch):
    a = add_model(db, "a", tier=1)
    b = add_model(db, "b", tier=2)
    agent = make_agent(db)
    task = task_for(db, tmp_path, model_id=a)
    calls = []
    started = asyncio.Event()

    async def fake_chat(model, messages, tools=None, **kw):
        calls.append(model["model"])
        if model["model"] == "a":
            started.set()
            await asyncio.Event().wait()  # stuck call until the switch cancels it
        return response(model, "done on b")

    monkeypatch.setattr(llm, "chat", fake_chat)
    events = []
    runner = asyncio.create_task(agent.run(task, lambda t, d: t != "delta" and events.append((t, d))))
    await asyncio.wait_for(started.wait(), 1)
    agent.request_model_switch(task["id"], b)
    result = await asyncio.wait_for(runner, 2)
    assert result == "done on b"
    assert calls == ["a", "b"]
    assert any(t == "model_selected" and d.get("manual") for t, d in events)
    assert "model_failed" not in [t for t, _ in events]
    assert db.get_model(a)["cooldown_until"] <= time.time()  # the old model is not cooled down
    saved = json.loads(db.get_task(task["id"])["models"])
    assert saved[-1] == "fake/b" and "fake/a" in saved


async def test_switch_wakes_a_retry_backoff(db, tmp_path, monkeypatch):
    a = add_model(db, "a", tier=1)
    b = add_model(db, "b", tier=2)
    agent = make_agent(db)
    task = task_for(db, tmp_path, model_id=a)
    calls = []

    async def fake_chat(model, messages, tools=None, **kw):
        calls.append(model["model"])
        if model["model"] == "a":
            raise llm.LLMError("boom", timeout=True)
        return response(model, "recovered on b")

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr("mrouteagent.agent.RETRY_DELAY_S", 30.0)  # must not wait it out
    events = []
    runner = asyncio.create_task(agent.run(task, lambda t, d: t != "delta" and events.append((t, d))))
    await wait_for_event(events, "retry")
    agent.request_model_switch(task["id"], b)
    started = time.monotonic()
    result = await asyncio.wait_for(runner, 1.5)
    assert result == "recovered on b"
    assert time.monotonic() - started < 1.0
    assert calls == ["a", "b"]
    assert any(t == "model_selected" and d.get("manual") for t, d in events)


async def test_switch_wakes_a_concurrency_slot_wait(db):
    a = add_model(db, "a", tier=1, concurrency=1)
    agent = make_agent(db)
    model = db.get_model(a)
    assert agent.scheduler.take(model)  # a is full, so the resolver waits in place
    events = []
    wake = asyncio.Event()
    waiter = asyncio.create_task(
        agent._take_call_slot(model, lambda t, d: events.append((t, d)), pinned_id=a, wake=wake))
    try:
        await wait_for_event(events, "model_wait")
        wake.set()
        assert await asyncio.wait_for(waiter, 1.0) is None
    finally:
        if not waiter.done():
            waiter.cancel()
        agent.scheduler.release(model)


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    a = add_model(state.db, "a", tier=1)
    b = add_model(state.db, "b", tier=2)
    off = add_model(state.db, "off", tier=3, enabled=False)
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.ids = {"a": a, "b": b, "off": off}
        yield c
    state.db.close()


def insert_task(client, task_id="t1", session_id="s1", mode="task", status="running"):
    db = client.state.db
    if db.get_session(session_id) is None:
        db.insert_session(session_id, "/tmp", "panel", "panel task", options="{}")
    db.insert_task(task_id, "work", "/tmp", "panel", session_id, mode)
    db.update_task(task_id, status=status)
    return task_id


def test_api_switches_running_task_and_pins_session(client):
    tid = insert_task(client)
    r = client.post(f"/api/tasks/{tid}/model", json={"model_id": client.ids["b"]})
    assert r.status_code == 200, r.text
    assert r.json()["model_id"] == client.ids["b"] and r.json()["model"] == "fake/b"
    session = client.state.db.get_session("s1")
    assert session["model_id"] == client.ids["b"] and session["auto_order"] is None
    assert client.state.agent._take_requested_model(tid)["id"] == client.ids["b"]


def test_api_queued_task_only_updates_session(client):
    tid = insert_task(client, task_id="tq", session_id="sq", status="queued")
    r = client.post(f"/api/tasks/{tid}/model", json={"model_id": client.ids["b"]})
    assert r.status_code == 200, r.text
    assert client.state.db.get_session("sq")["model_id"] == client.ids["b"]
    assert not client.state.agent._switch_pending(tid)


def test_api_rejects_non_task_final_and_invalid_models(client):
    tid = insert_task(client, task_id="tc", session_id="sc", mode="chat")
    assert client.post(f"/api/tasks/{tid}/model", json={"model_id": client.ids["b"]}).status_code == 409
    tf = insert_task(client, task_id="tf", session_id="sf", status="succeeded")
    assert client.post(f"/api/tasks/{tf}/model", json={"model_id": client.ids["b"]}).status_code == 409
    live = insert_task(client, task_id="tl", session_id="sl")
    assert client.post(f"/api/tasks/{live}/model", json={"model_id": 999999}).status_code == 404
    assert client.post(f"/api/tasks/{live}/model", json={"model_id": client.ids["off"]}).status_code == 400
