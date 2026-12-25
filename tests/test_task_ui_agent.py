"""ADR 0133：任务子 agent 不再使用 agent 角色——面板建任务/任务列表/任务详情
都不再传、不再过滤、不再展示 agent；旧客户端带上的 agent 被忽略，任务用通用 agent。"""

from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.tmp = tmp_path
        yield c
    state.db.close()


def create(client, body):
    body = {"instruction": "test", "cwd": str(client.tmp), **body}
    return client.post("/api/tasks", json=body)


def settled(client, tid):
    for _ in range(100):
        task = client.get(f"/api/tasks/{tid}").json()
        if task["status"] in ("succeeded", "failed", "over_limit"):
            return task
        time.sleep(0.02)
    return client.get(f"/api/tasks/{tid}").json()


def test_create_task_ignores_agent_and_keeps_timeout(client):
    r = create(client, {"agent": "reviewer", "timeout_s": 600})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    task = settled(client, tid)
    assert task["status"] == "succeeded"
    row = client.state.db.one("SELECT agent, timeout_s FROM tasks WHERE id = ?", (tid,))
    assert row["agent"] == ""
    assert row["timeout_s"] == 600  # no selected agent owns the time limit any more


def test_create_task_does_not_validate_agent(client):
    r = create(client, {"agent": "no-such-agent"})
    assert r.status_code == 200, r.text
    assert settled(client, r.json()["id"])["status"] == "succeeded"


def test_list_tasks_has_no_agent_filter_or_column(client):
    tid = create(client, {}).json()["id"]
    settled(client, tid)
    out = client.get("/api/tasks", params={"agent": "reviewer"}).json()
    assert "agent_filter" not in out
    assert out["total"] == 1
    assert "agent" not in out["items"][0]
    # an illegal agent name no longer yields a 400 either
    assert client.get("/api/tasks", params={"agent": "Bad-Name"}).status_code == 200


def test_task_detail_has_no_agent_brief(client):
    tid = create(client, {}).json()["id"]
    settled(client, tid)
    task = client.get(f"/api/tasks/{tid}").json()
    assert "agent_brief" not in task
    assert task["agent"] == ""
