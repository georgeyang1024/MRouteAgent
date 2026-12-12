"""票 05 的后端：任务列表 agent 过滤、详情 agent 项、面板建任务传 agent。

GET /api/tasks 加 agent 过滤（空＝全部，main 哨兵＝主 agent，其余精确匹配），
items 带 agent 列；GET /tasks/{id} 带 agent + agent_brief；POST /api/tasks
接受 agent（按 cwd 校验，找不到/有误 400 并列出可用清单），带了 agent 就不落
timeout_s（时限由 agent 或子智能体设置决定，ADR 0116）。
"""

from __future__ import annotations

from urllib.parse import urlencode

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents
from mrouteagent.app import State, create_app


AGENT_YAML = "description: 只读评审者\nicon: 🔍\nmax_steps: 9\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    system_agents = tmp_path / "agents"
    system_agents.mkdir()
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(system_agents))
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.layout = {"tmp": tmp_path, "agents": system_agents}
        yield c
    state.db.close()


def sys_agent(client, name, text=AGENT_YAML):
    file = client.layout["agents"] / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def proj_agent(client, name, text=AGENT_YAML):
    directory = client.layout["tmp"] / ".agents" / "agents"
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def submit_task(client, instruction, timeout_s=None, agent=None):
    body = {"instruction": instruction, "cwd": str(client.layout["tmp"])}
    if timeout_s is not None:
        body["timeout_s"] = timeout_s
    if agent is not None:
        body["agent"] = agent
    r = client.post("/api/tasks", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def list_tasks(client, **params):
    r = client.get("/api/tasks?" + urlencode(params))
    assert r.status_code == 200, r.text
    return r.json()


def get_task(client, task_id):
    r = client.get(f"/api/tasks/{task_id}")
    assert r.status_code == 200, r.text
    return r.json()


def settled(client, task_id):
    for _ in range(100):
        task = get_task(client, task_id)
        if task["status"] in ("succeeded", "failed", "over_limit"):
            return task
        import time
        time.sleep(0.02)
    return get_task(client, task_id)


# -- GET /api/tasks: 过滤参数 ---------------------------------------------------

def test_list_tasks_includes_agent_column(client):
    tid = submit_task(client, "main task")
    settled(client, tid)
    out = list_tasks(client)
    assert "agent" in out["items"][0]
    assert out["items"][0]["agent"] == ""
    assert out["agent_filter"] == ""


def test_list_tasks_main_sentinel_filters_empty_agent(client):
    db = client.state.db
    main = submit_task(client, "main one")
    named = submit_task(client, "named one")
    db.execute("UPDATE tasks SET agent = ? WHERE id = ?", ("reviewer", named))
    settled(client, main)
    settled(client, named)

    out = list_tasks(client, agent="main")
    assert out["agent_filter"] == "main"
    assert out["total"] == 1
    assert out["items"][0]["id"] == main
    assert out["items"][0]["agent"] == ""

    # 空参数＝全部
    assert list_tasks(client, agent="")["total"] == 2


def test_list_tasks_filters_by_exact_agent_name(client):
    db = client.state.db
    a = submit_task(client, "for reviewer")
    b = submit_task(client, "for builder")
    c = submit_task(client, "for main")
    for tid, name in ((a, "reviewer"), (b, "builder")):
        db.execute("UPDATE tasks SET agent = ? WHERE id = ?", (name, tid))
        settled(client, tid)
    settled(client, c)

    out = list_tasks(client, agent="reviewer")
    assert out["total"] == 1
    assert out["items"][0]["id"] == a
    assert out["items"][0]["agent"] == "reviewer"
    assert list_tasks(client, agent="builder")["total"] == 1
    assert list_tasks(client, agent="main")["total"] == 1


def test_list_tasks_unknown_agent_matches_nothing(client):
    tid = submit_task(client, "a task")
    settled(client, tid)
    out = list_tasks(client, agent="ghost")
    assert out["total"] == 0 and out["items"] == []
    assert out["agent_filter"] == "ghost"


def test_list_tasks_illegal_agent_name_is_400(client):
    r = client.get("/api/tasks", params={"agent": "Bad-Name"})
    assert r.status_code == 400
    assert "不合规" in r.json()["detail"]


def test_list_tasks_agent_combines_with_status_and_q(client):
    db = client.state.db
    a = submit_task(client, "review the code")
    b = submit_task(client, "build the project")
    c = submit_task(client, "test the feature")
    for tid, name, status in ((a, "reviewer", "succeeded"), (b, "reviewer", "failed"),
                              (c, "builder", "succeeded")):
        settled(client, tid)
        db.execute("UPDATE tasks SET agent = ?, status = ? WHERE id = ?", (name, status, tid))

    out = list_tasks(client, agent="reviewer", status="succeeded")
    assert out["total"] == 1 and out["items"][0]["id"] == a
    out = list_tasks(client, agent="reviewer", q="build")
    assert out["total"] == 1 and out["items"][0]["id"] == b


# -- GET /tasks/{id}: agent + agent_brief --------------------------------------

def test_get_task_agent_and_brief_for_main(client):
    tid = submit_task(client, "main task")
    settled(client, tid)
    task = get_task(client, tid)
    assert task["agent"] == ""
    assert task["agent_brief"] is None  # never confused with a broken agent


def test_get_task_agent_brief_reports_missing_file(client):
    db = client.state.db
    tid = submit_task(client, "named task")
    settled(client, tid)
    db.execute("UPDATE tasks SET agent = ? WHERE id = ?", ("gone", tid))
    task = get_task(client, tid)
    assert task["agent"] == "gone"
    assert task["agent_brief"]["name"] == "gone"
    assert task["agent_brief"]["status"] == "missing"
    assert task["agent_brief"]["error"]


def test_get_task_agent_brief_reports_icon_and_description(client):
    sys_agent(client, "reviewer")
    db = client.state.db
    tid = submit_task(client, "named task", agent="reviewer")
    settled(client, tid)
    task = get_task(client, tid)
    assert task["agent"] == "reviewer"
    brief = task["agent_brief"]
    assert brief["status"] == "ok"
    assert brief["icon"] == "🔍"
    assert brief["description"] == "只读评审者"
    assert brief["source"] == "system"


# -- POST /api/tasks: agent 校验与 timeout_s -----------------------------------

def test_create_task_with_system_agent(client):
    sys_agent(client, "reviewer")
    tid = submit_task(client, "review it", agent="reviewer")
    task = settled(client, tid)
    assert task["agent"] == "reviewer"
    assert task["timeout_s"] is None  # no timeout_s was passed


def test_create_task_with_project_agent(client):
    proj_agent(client, "reviewer", "description: 项目评审者\nicon: 🧪\n")
    tid = submit_task(client, "review it", agent="reviewer")
    task = settled(client, tid)
    assert task["agent"] == "reviewer"
    assert task["agent_brief"]["icon"] == "🧪"
    assert task["agent_brief"]["source"] == "project"


def test_create_task_with_agent_ignores_timeout_s(client):
    sys_agent(client, "reviewer", AGENT_YAML + "timeout_s: 12\n")
    tid = submit_task(client, "review it", timeout_s=600, agent="reviewer")
    task = settled(client, tid)
    assert task["agent"] == "reviewer"
    assert task["timeout_s"] is None  # the caller's 600 is not stored
    db = client.state.db
    assert db.one("SELECT timeout_s FROM tasks WHERE id = ?", (tid,))["timeout_s"] is None
    assert db.one("SELECT agent FROM tasks WHERE id = ?", (tid,))["agent"] == "reviewer"


def test_create_task_without_agent_keeps_timeout_s(client):
    tid = submit_task(client, "plain task", timeout_s=600)
    task = settled(client, tid)
    assert task["agent"] == ""
    assert task["timeout_s"] == 600


def test_create_task_unknown_agent_is_400_with_available_list(client):
    sys_agent(client, "reviewer")
    body = {"instruction": "test", "cwd": str(client.layout["tmp"]), "agent": "ghost"}
    r = client.post("/api/tasks", json=body)
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "ghost" in detail
    assert "reviewer" in detail  # available names are listed
    assert client.state.db.one("SELECT COUNT(*) AS n FROM tasks")["n"] == 0


def test_create_task_invalid_agent_file_is_400(client):
    sys_agent(client, "broken", "model: 不是映射\n")
    body = {"instruction": "test", "cwd": str(client.layout["tmp"]), "agent": "broken"}
    r = client.post("/api/tasks", json=body)
    assert r.status_code == 400
    assert "broken" in r.json()["detail"]
    assert client.state.db.one("SELECT COUNT(*) AS n FROM tasks")["n"] == 0


def test_create_task_agent_name_is_stripped(client):
    sys_agent(client, "reviewer")
    tid = submit_task(client, "review it", agent="  reviewer  ")
    task = settled(client, tid)
    assert task["agent"] == "reviewer"
