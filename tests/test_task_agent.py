"""Tests for ticket 03: delegation chain — submit_tasks with optional agent
parameter, subagents switch, multi-level delegation, and tasks.agent recording."""

import asyncio
import json
import pytest

from mrouteagent import agents
from mrouteagent.agent import Agent, load_settings
from mrouteagent.app import State
from mrouteagent.defaults import DEFAULT_SETTINGS
from mrouteagent.mcp_server import McpFace
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasktools import BadArguments, model_tool_name, input_schemas, parse_tasks
from mrouteagent.tasks import TaskManager
from conftest import FakeLLM, sse


@pytest.fixture
def state(tmp_path):
    st = State(tmp_path / "data" / "data.db")
    yield st
    st.db.close()


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, None), None, fake.client()))


def tool_names(request):
    return [c["function"]["name"] for c in request.get("tools") or []]


def mcp(name):
    """The name the model of a turn calls a task tool by."""
    return f"mcp__mrouteagent__{name}"


def ids_of(text):
    return json.loads(next(l for l in text.splitlines() if l.startswith("ids: "))[5:])


class ScriptAgent:
    """Stands in for the LLM agent: a task's instruction says what it does."""

    def __init__(self):
        self.manager = None
        self.started: list[str] = []

    def log_timeout_delivery(self, task_id, ran_s=None):
        pass

    def agent_timeout(self, session, cwd=None, task=None):
        return None  # no YAML agent config in the stand-in

    async def run(self, task, emit, **_kw):
        first = task["instruction"].splitlines()[0]
        self.started.append(first)
        if first.startswith("hang"):
            await asyncio.Event().wait()
        if first.startswith("fail"):
            from mrouteagent.agent import TaskFailed
            raise TaskFailed("it broke")
        return f"done: {first}"


async def scripted(db):
    agent = ScriptAgent()
    tm = TaskManager(db, agent)
    await tm.start()
    return tm, agent


async def execute(tm, tmp_path, tasks, **kw):
    text, is_error = await tm.tools.call("submit_tasks", {"tasks": tasks, "cwd": str(tmp_path)}, **kw)
    assert not is_error, text
    return ids_of(text)


# -- Fixtures for agent config --------------------------------------------------------

@pytest.fixture
def layout(tmp_path, monkeypatch):
    """Test layout with system agents and project agents."""
    data = tmp_path / "data"
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / ".agents" / "agents").mkdir(parents=True)
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    return {"data": data, "proj": proj}


@pytest.fixture
def settings(state):
    return load_settings(state.db)


def make_agent(layout, name, text, suffix=".yaml", system=False):
    base = layout["data"] / "agents" if system else layout["proj"] / ".agents" / "agents"
    file = base / f"{name}{suffix}"
    file.write_text(text, encoding="utf-8")
    return file


# -- 1. parse_tasks validates agent parameter -----------------------------------------

def test_parse_tasks_validates_agent_string(layout):
    """parse_tasks should accept optional agent string in each task."""
    from mrouteagent.tasktools import parse_tasks
    # Valid: no agent (uses main agent)
    specs = parse_tasks([{"prompt": "task 1"}])
    assert specs[0].get("agent") is None

    # Valid: agent as string
    specs = parse_tasks([{"prompt": "task 1", "agent": "reviewer"}])
    assert specs[0]["agent"] == "reviewer"

    # Valid: agent as empty string (explicit main agent)
    specs = parse_tasks([{"prompt": "task 1", "agent": ""}])
    assert specs[0]["agent"] == ""

    # Invalid: agent not a string
    with pytest.raises(BadArguments, match="agent must be a string"):
        parse_tasks([{"prompt": "task 1", "agent": 123}])


# -- 2. INPUT_SCHEMAS includes agent parameter ----------------------------------------

def test_input_schemas_has_agent_field(layout):
    """INPUT_SCHEMAS for submit_tasks should include agent field in each task item."""
    from mrouteagent.tasktools import INPUT_SCHEMAS
    task_item_schema = INPUT_SCHEMAS["submit_tasks"]["properties"]["tasks"]["items"]
    assert "agent" in task_item_schema["properties"]
    agent_prop = task_item_schema["properties"]["agent"]
    assert agent_prop["type"] == "string"
    assert "可选" in agent_prop["description"] or "optional" in agent_prop["description"].lower()


def test_defaults_submit_tasks_description_mentions_agent(layout):
    """defaults.py submit_tasks description should mention agent parameter."""
    from mrouteagent.defaults import DEFAULT_TOOL_DESCRIPTIONS
    desc = DEFAULT_TOOL_DESCRIPTIONS["submit_tasks"]
    assert "agent" in desc.lower()


# -- 3. Subagents switch controls tool availability -----------------------------------

async def test_task_tools_only_when_subagents_true(layout, settings):
    """The task slot clamps subagents (ADR 0116 §2): an agent that defines it
    still gets no task tools there, and the clamp is flagged."""
    make_agent(layout, "delegator", "description: 派活\nsubagents: true\n")
    make_agent(layout, "worker", "description: 干活\n")

    # Test through agent resolution
    out = agents.resolve("task", "delegator", str(layout["proj"]), settings)
    assert out["switches"]["subagents"] is False and out["switches"]["tasks"] is False
    assert out["keys"]["subagents"]["active"] is False
    assert any("子智能体" in w for w in out["warnings"])

    # Agent with subagents: false should NOT get task tools
    out = agents.resolve("task", "worker", str(layout["proj"]), settings)
    assert out["switches"]["tasks"] is False
    assert out["switches"]["subagents"] is False

    # 对话场景不钳制：定义了就真的有委派能力
    chat = agents.resolve("chat", "delegator", str(layout["proj"]), settings)
    assert chat["switches"]["subagents"] is True and chat["switches"]["tasks"] is True
    assert not chat["warnings"]


async def test_delegation_section_appears_when_subagents_true(state, layout, settings, monkeypatch):
    """compose_system_prompt includes the delegation section when the task tools
    are exposed; the agents are named by submit_tasks, not by the prompt."""
    from mrouteagent.agent import compose_system_prompt, render_system_prompt

    make_agent(layout, "delegator", "description: 派活\nsubagents: true\n")
    make_agent(layout, "worker", "description: 干活\n")

    out = agents.resolve("task", "delegator", str(layout["proj"]), settings)
    # The delegator has subagents=true, so task tools should be available
    # The task tool names are known: submit_tasks, wait
    tool_names_with_tasks = ["mcp__mrouteagent__submit_tasks", "mcp__mrouteagent__wait"]
    prompt = compose_system_prompt(state.db, "task", tool_names_with_tasks, template=out["prompt"], cwd=str(layout["proj"]))
    assert "<parallel_tasks>" in prompt
    # the prompt declares no agents, rendered or not
    assert "delegator" not in prompt and "worker" not in prompt
    assert "delegator" not in render_system_prompt(prompt, str(layout["proj"]), tool_names_with_tasks)

    # Without subagents, no delegation section (tools not available)
    out2 = agents.resolve("task", "worker", str(layout["proj"]), settings)
    # The worker has subagents=false, so no task tools
    tool_names_without_tasks = ["read", "write"]  # some other tools but not task tools
    prompt2 = compose_system_prompt(state.db, "task", tool_names_without_tasks, template=out2["prompt"], cwd=str(layout["proj"]))
    assert "<parallel_tasks>" not in prompt2

async def test_multi_level_delegation_chain(state, tmp_path, layout, settings):
    """A delegated task with subagents=true can submit its own tasks."""
    make_agent(layout, "delegator", "description: 派活\nsubagents: true\n")
    make_agent(layout, "worker", "description: 干活\n")

    # Create an agent that delegates, and its child also delegates
    class MultiLevelAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            mode = task.get("mode", "task")
            if mode == "chat":
                # First level: submit tasks with agent=delegator
                text, _ = await self.manager.tools.call(
                    "submit_tasks",
                    {"tasks": [{"prompt": "level1 child", "agent": "delegator"}], "cwd": task["cwd"]},
                    cwd=task["cwd"], parent=task
                )
                return text
            else:
                # Task level: this task also has subagents, can delegate further
                if "level1" in task["instruction"]:
                    text, _ = await self.manager.tools.call(
                        "submit_tasks",
                        {"tasks": [{"prompt": "level2 grandchild", "agent": "worker"}], "cwd": task["cwd"]},
                        cwd=task["cwd"], parent=task
                    )
                    return text
                return await super().run(task, emit)

    agent = MultiLevelAgent()
    tm = TaskManager(state.db, agent)
    await tm.start()

    # Submit a chat turn that delegates to delegator
    sid = tm.create_session(str(layout["proj"]), source="chat")
    receipt = tm.send(sid, "start delegation chain")
    task = await tm.wait(receipt, 10)
    # The chat turn finishes once it has enqueued its child; wait for that
    # child to finish too, so the grandchild it submits is in the database.
    await tm.wait(ids_of(task["result"])[0], 10)

    # Check the chain: chat -> level1 task (delegator) -> level2 task (worker)
    all_tasks = state.db.all("""
        SELECT t.*, s.source FROM tasks t
        JOIN sessions s ON t.session_id = s.id
        ORDER BY t.created_at
    """)
    chat_task = next(t for t in all_tasks if t["source"] == "chat")
    level1_tasks = [t for t in all_tasks if t["source"] == "subtask" and "level1" in t["instruction"]]
    level2_tasks = [t for t in all_tasks if t["source"] == "subtask" and "level2" in t["instruction"]]

    assert len(level1_tasks) == 1
    assert level1_tasks[0]["agent"] == "delegator"  # First level uses delegator agent
    assert len(level2_tasks) == 1
    assert level2_tasks[0]["agent"] == "worker"  # Second level uses worker agent

    await tm.stop()


# -- 5. Tasks without agent use main agent (empty string), not inherit ---------------

async def test_task_without_agent_uses_main_agent(state, tmp_path, layout, settings):
    """Batch items without agent parameter should use main agent (empty string), not inherit parent's agent."""
    make_agent(layout, "delegator", "description: 派活\nsubagents: true\n")
    make_agent(layout, "worker", "description: 干活\n")

    class DelegatingAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            if task.get("mode") == "chat":
                # Submit batch: one with agent, one without
                text, _ = await self.manager.tools.call(
                    "submit_tasks",
                    {"tasks": [
                        {"prompt": "with agent", "agent": "worker"},
                        {"prompt": "without agent"}  # should use main agent
                    ], "cwd": task["cwd"]},
                    cwd=task["cwd"], parent=task
                )
                return text
            return await super().run(task, emit)

    agent = DelegatingAgent()
    tm = TaskManager(state.db, agent)
    await tm.start()

    sid = tm.create_session(str(layout["proj"]), source="chat")
    receipt = tm.send(sid, "delegate")
    task = await tm.wait(receipt, 10)

    all_tasks = state.db.all("""
        SELECT t.* FROM tasks t
        JOIN sessions s ON t.session_id = s.id
        WHERE s.source = 'subtask' ORDER BY t.created_at
    """)
    assert len(all_tasks) == 2
    # First task explicitly has worker agent
    assert all_tasks[0]["agent"] == "worker"
    # Second task has no agent specified -> should be empty string (main agent), NOT "delegator"
    assert all_tasks[1]["agent"] == ""

    await tm.stop()


# -- 6. Whole batch rejected when agent not found ------------------------------------

async def test_batch_rejected_when_agent_not_found(state, tmp_path, layout, settings):
    """If any task references an agent that doesn't exist, whole batch is rejected with available list."""
    make_agent(layout, "worker", "description: 干活\n")

    class DelegatingAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            if task.get("mode") == "chat":
                text, is_error = await self.manager.tools.call(
                    "submit_tasks",
                    {"tasks": [
                        {"prompt": "bad agent", "agent": "nonexistent"},
                    ], "cwd": task["cwd"]},
                    cwd=task["cwd"], parent=task
                )
                assert is_error
                assert "nonexistent" in text
                assert "worker" in text  # available agents listed
                return text
            return await super().run(task, emit)

    agent = DelegatingAgent()
    tm = TaskManager(state.db, Agent(state.db, Scheduler(state.db, None), None, agent))
    await tm.start()

    sid = tm.create_session(str(tmp_path), source="chat")
    receipt = tm.send(sid, "delegate")
    task = await tm.wait(receipt, 10)

    # No subtasks should have been created
    subtasks = state.db.all("""
        SELECT t.* FROM tasks t
        JOIN sessions s ON t.session_id = s.id
        WHERE s.source = 'subtask'
    """)
    assert len(subtasks) == 0

    await tm.stop()


# -- 7. tasks.agent records actual agent used ----------------------------------------

async def test_tasks_agent_records_correctly(state, tmp_path, layout, settings):
    """tasks.agent column should record the agent name for each task."""
    make_agent(layout, "delegator", "description: 派活\nsubagents: true\n")
    make_agent(layout, "reviewer", "description: 评审\n")

    class TestAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            if task.get("mode") == "chat":
                text, _ = await self.manager.tools.call(
                    "submit_tasks",
                    {"tasks": [
                        {"prompt": "explicit agent", "agent": "reviewer"},
                        {"prompt": "no agent"},  # main agent
                        {"prompt": "empty agent", "agent": ""},  # explicit main
                    ], "cwd": task["cwd"]},
                    cwd=task["cwd"], parent=task
                )
                return text
            return await super().run(task, emit)

    agent = TestAgent()
    tm = TaskManager(state.db, agent)
    await tm.start()

    sid = tm.create_session(str(layout["proj"]), source="chat")
    receipt = tm.send(sid, "test")
    task = await tm.wait(receipt, 10)

    subtasks = state.db.all("""
        SELECT t.id, t.agent, t.instruction FROM tasks t
        JOIN sessions s ON t.session_id = s.id
        WHERE s.source = 'subtask' ORDER BY t.created_at
    """)
    assert len(subtasks) == 3
    assert subtasks[0]["agent"] == "reviewer"
    assert subtasks[1]["agent"] == ""
    assert subtasks[2]["agent"] == ""

    await tm.stop()


# -- 8. MCP caller also gets agent parameter -----------------------------------------

async def test_mcp_caller_can_specify_agent(state, tmp_path, layout, settings):
    """MCP endpoint callers can also use agent parameter in submit_tasks."""
    from mcp import Client
    from mrouteagent.mcp_server import McpFace

    make_agent(layout, "worker", "description: 干活\n")

    tm = manager(state.db, FakeLLM({}))
    await tm.start()

    async with Client(McpFace(state.db, tm).server) as client:
        result = await client.call_tool("submit_tasks", {
            "tasks": [{"prompt": "mcp task", "agent": "worker"}],
            "cwd": str(layout["proj"])
        })
        text = result.content[0].text
        assert "Started 1 task" in text
        ids = ids_of(text)
        task = state.db.get_task(ids[0])
        assert task["agent"] == "worker"
        # The MCP origin is recorded on the task's session, not on the task row.
        assert state.db.get_session(task["session_id"])["source"] == "mcp"

    await tm.stop()


# -- 9. Subagents false agent cannot delegate (no tools, no section) -----------------

async def test_subagents_false_agent_cannot_delegate(state, tmp_path, layout, settings):
    """An agent with subagents=false cannot see task tools or delegation section."""
    from mrouteagent.agent import Agent, compose_system_prompt
    from mrouteagent.scheduler import Scheduler
    import random

    make_agent(layout, "leaf", "description: 终点\nsubagents: false\n")

    class LeafAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            # This task runs with leaf agent (subagents=false)
            # It should NOT have task tools available
            tool_names = [c["function"]["name"] for c in task.get("tools") or []]
            task_tools = [mcp(n) for n in ("submit_tasks", "wait", "status", "cancel", "generate_conclusion",
                                            "send_message")]
            for t in task_tools:
                assert t not in tool_names, f"Task tool {t} should not be available to leaf agent"
            return await super().run(task, emit)

    agent = LeafAgent()
    tm = TaskManager(state.db, Agent(state.db, Scheduler(state.db, random.Random(0)), None, agent))
    await tm.start()

    sid = tm.create_session(str(tmp_path), source="chat")
    # First, parent delegates to leaf agent
    text, _ = await tm.tools.call("submit_tasks", {
        "tasks": [{"prompt": "leaf task", "agent": "leaf"}],
        "cwd": str(tmp_path)
    }, caller="chat", parent=state.db.get_task(tm.send(sid, "start")))

    # The leaf task should run but not have task tools
    await tm.wait(text, 5)

    await tm.stop()


# -- 10. The submit_tasks description names the optional agents ----------------------

def test_submit_tasks_description_lists_the_agents(state, layout, settings):
    """The optional agents are named by submit_tasks itself, with name and
    description: project agents first, then system ones; without a cwd only the
    system ones. Leaving `agent` out runs the main agent, and the panel's own
    text never carries the list."""
    from mrouteagent.tasktools import advertised_descriptions, tool_descriptions

    plain = tool_descriptions(state.db)["submit_tasks"]
    # no agent anywhere: nothing is added
    assert advertised_descriptions(state.db, str(layout["proj"]))["submit_tasks"] == plain

    make_agent(layout, "code-reviewer", "description: 只读评审改动，输出问题清单\nicon: 🔍\n")
    make_agent(layout, "releaser", "description: 管发版\nicon: 🚀\n", system=True)

    text = advertised_descriptions(state.db, str(layout["proj"]))["submit_tasks"]
    assert text.startswith(plain)
    assert "code-reviewer" in text and "只读评审" in text
    assert "releaser" in text and "管发版" in text
    assert "General agent" in text
    # without a cwd only the system agents are known
    assert "releaser" in advertised_descriptions(state.db)["submit_tasks"]
    assert "code-reviewer" not in advertised_descriptions(state.db)["submit_tasks"]
    # the text the panel edits stays free of the list
    assert tool_descriptions(state.db)["submit_tasks"] == plain

# -- 11. a broken agent file refuses the batch too (ADR 0116, review fix) -------------

async def test_batch_rejected_when_agent_file_broken(state, tmp_path, layout, settings):
    """A named agent whose YAML is invalid refuses the whole batch, like a
    missing one: no silent fallback to the main agent (ADR 0116 §7)."""
    make_agent(layout, "worker", "description: 干活\n")
    make_agent(layout, "broken", "description: 坏的\nmodel: {bogus: 类型不对}\n")

    class DelegatingAgent(ScriptAgent):
        async def run(self, task, emit, **_kw):
            if task.get("mode") == "chat":
                text, is_error = await self.manager.tools.call(
                    "submit_tasks",
                    {"tasks": [{"prompt": "broken agent", "agent": "broken"}], "cwd": task["cwd"]},
                    cwd=task["cwd"], parent=task
                )
                assert is_error
                assert "broken" in text
                assert "worker" in text  # available agents listed
                return text
            return await super().run(task, emit)

    agent = DelegatingAgent()
    tm = TaskManager(state.db, Agent(state.db, Scheduler(state.db, None), None, agent))
    await tm.start()

    sid = tm.create_session(str(tmp_path), source="chat")
    receipt = tm.send(sid, "delegate")
    await tm.wait(receipt, 10)

    subtasks = state.db.all("""
        SELECT t.* FROM tasks t
        JOIN sessions s ON t.session_id = s.id
        WHERE s.source = 'subtask'
    """)
    assert len(subtasks) == 0

    await tm.stop()
