"""ADR 0133：任务子 agent 只用通用 agent。

submit_tasks 不再有 agent 参数，工具描述不再列可用 agent；旧调用方带来的
agent 被忽略；任务行 tasks.agent 为空；运行时任务轮（mode='task'）永远选
通用 agent，即使旧任务行还留着 agent 名字。委派仍由对话/接入/值守 agent 的
subagents 开关决定，派出去的任务由通用 agent 执行。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from mrouteagent import agents
from mrouteagent.agent import Agent, load_settings
from mrouteagent.app import State
from mrouteagent.defaults import DEFAULT_TOOL_DESCRIPTIONS, DEFAULT_SETTINGS
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasktools import INPUT_SCHEMAS, parse_tasks, tool_descriptions
from mrouteagent.tasks import TaskManager
from conftest import FakeLLM


@pytest.fixture
def state(tmp_path):
    st = State(tmp_path / "data" / "data.db")
    yield st
    st.db.close()


class ScriptAgent:
    """Minimal stand-in for Agent: records what it runs."""

    def __init__(self):
        self.started: list[str] = []

    def log_timeout_delivery(self, task_id, ran_s=None):
        pass

    def agent_timeout(self, session, cwd=None, task=None):
        return None

    async def run(self, task, emit, **_kw):
        first = task["instruction"].splitlines()[0]
        self.started.append(first)
        return f"done: {first}"


async def scripted(db):
    agent = ScriptAgent()
    tm = TaskManager(db, agent)
    await tm.start()
    return tm, agent


def ids_of(text):
    return json.loads(next(line for line in text.splitlines() if line.startswith("ids: "))[5:])


# -- 1. submit_tasks 不再有 agent 参数 -------------------------------------------

def test_parse_tasks_ignores_legacy_agent():
    specs = parse_tasks([
        {"prompt": "one", "agent": "reviewer"},
        {"prompt": "two", "agent": 123},  # legacy invalid type is ignored too
        {"prompt": "three"},
    ])
    assert [s["prompt"] for s in specs] == ["one", "two", "three"]
    assert all("agent" not in s for s in specs)


def test_input_schema_and_descriptions_have_no_agent_parameter():
    item = INPUT_SCHEMAS["submit_tasks"]["properties"]["tasks"]["items"]
    assert "agent" not in item["properties"]
    text = DEFAULT_TOOL_DESCRIPTIONS["submit_tasks"].lower()
    assert "`agent` parameter" not in text and "optional agent" not in text
    assert "general agent" in text


def test_description_does_not_list_available_agents(tmp_path, monkeypatch):
    data = tmp_path / "agents"
    data.mkdir()
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data))
    (data / "reviewer.yaml").write_text("description: 只读评审\n", encoding="utf-8")
    st = State(tmp_path / "data.db")
    try:
        text = tool_descriptions(st.db)["submit_tasks"]
        assert "reviewer" not in text and "Optional agents" not in text
    finally:
        st.db.close()


# -- 2. 任务行永远记录通用 agent（空串） ------------------------------------------

async def test_submit_and_batch_ignore_agent_and_record_general(state, tmp_path):
    tm, agent = await scripted(state.db)
    tasks, is_error = await tm.tools.call(
        "submit_tasks",
        {"tasks": [{"prompt": "child", "agent": "reviewer"}], "cwd": str(tmp_path)},
    )
    assert not is_error, tasks
    tid = ids_of(tasks)[0]
    await tm.wait(tid, 5)
    assert state.db.get_task(tid)["agent"] == ""
    assert agent.started == ["child"]

    receipt = tm.submit("direct", str(tmp_path), source="panel")
    await tm.wait(receipt, 5)
    assert state.db.get_task(receipt)["agent"] == ""
    await tm.stop()


# -- 3. 运行时任务轮永远选通用 agent，即使旧行有 agent 名字 -----------------------

def test_selected_agent_for_task_is_always_general():
    session = {"agent": "reviewer", "source": "chat", "caller": "", "ext_source": ""}
    assert Agent._selected_agent(session, {"mode": "task", "agent": "reviewer"}) == ("", "")
    assert Agent._selected_agent(session, {"mode": "task", "agent": ""}) == ("", "")
    # 对话轮照旧用会话的 agent
    assert Agent._selected_agent(session, {"mode": "chat", "agent": "other"}) == ("chat", "reviewer")
    assert Agent._selected_agent(session, {"mode": "compact"}) == ("chat", "reviewer")


def test_agent_config_returns_none_for_task_even_with_old_agent_name(state, tmp_path):
    reviewer = tmp_path / "agents"
    reviewer.mkdir()
    (reviewer / "reviewer.yaml").write_text("description: 评审\n", encoding="utf-8")
    prev = agents.SYSTEM_AGENTS_ROOT
    agents.SYSTEM_AGENTS_ROOT = str(reviewer)
    try:
        agent = Agent(state.db, Scheduler(state.db, None))
        settings = load_settings(state.db)
        session = {"agent": "reviewer", "source": "chat", "caller": "", "ext_source": "", "cwd": str(tmp_path)}
        assert agent.agent_config(session, settings, str(tmp_path), {"mode": "task", "agent": "reviewer"}) is None
        assert agent.agent_config(session, settings, str(tmp_path), {"mode": "chat", "agent": "reviewer"}) is not None
    finally:
        agents.SYSTEM_AGENTS_ROOT = prev


# -- 4. agent 位置只剩三个；subagents 开关仍控制委派 -------------------------------

def test_task_is_no_longer_an_agent_slot():
    assert agents.SLOTS == ("chat", "integration", "assistant")
    with pytest.raises(ValueError):
        agents.resolve("task", "x", ".", {})
    limits = {item["key"]: item for item in agents.scenario_limits()}
    assert limits == {
        "schedules": {"key": "schedules", "scenarios": ["assistant"], "reason": limits["schedules"]["reason"]},
        "vision": {"key": "vision", "scenarios": ["integration"], "reason": limits["vision"]["reason"]},
        "computer": {"key": "computer", "scenarios": ["assistant"], "reason": limits["computer"]["reason"]},
    }


def test_subagents_still_allows_delegation_in_chat(tmp_path, state):
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "delegator.yaml").write_text("description: 派活\nsubagents: true\n", encoding="utf-8")
    (folder / "leaf.yaml").write_text("description: 终点\nsubagents: false\n", encoding="utf-8")
    prev = agents.SYSTEM_AGENTS_ROOT
    agents.SYSTEM_AGENTS_ROOT = str(folder)
    try:
        settings = load_settings(state.db)
        out = agents.resolve("chat", "delegator", str(tmp_path), settings)
        assert out["switches"]["subagents"] is True and out["switches"]["tasks"] is True
        leaf = agents.resolve("chat", "leaf", str(tmp_path), settings)
        assert leaf["switches"]["subagents"] is False and leaf["switches"]["tasks"] is False
    finally:
        agents.SYSTEM_AGENTS_ROOT = prev
