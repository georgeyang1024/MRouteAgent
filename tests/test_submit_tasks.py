"""The task tools: submit_tasks starts a batch in parallel, with optional
dependencies; wait, status and cancel work on the ids it returns. The same
tools serve MCP callers and the model of a top-level turn."""

import asyncio
import json
import random

from mcp import Client

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent, OverLimit, TaskFailed
from mrouteagent.defaults import DEFAULT_MODE_PROMPTS, DEFAULT_SETTINGS, DEFAULT_TOOL_DESCRIPTIONS
from mrouteagent.mcp_server import McpFace
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager
from mrouteagent.tasktools import input_schemas, tool_descriptions


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


def tool_names(request):
    return [c["function"]["name"] for c in request.get("tools") or []]


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


def mcp(name):
    """The name the model of a turn calls a task tool by."""
    return f"mcp__mrouteagent__{name}"


def ids_of(text):
    return json.loads(next(l for l in text.splitlines() if l.startswith("ids: "))[5:])


class ScriptAgent:
    """Stands in for the LLM agent: a task's instruction says what it does.
    `hang` never ends, `fail` fails, `slow` takes a moment, anything else
    succeeds at once with `done: <first line>`."""

    def __init__(self):
        self.manager = None
        self.started: list[str] = []
        self.peak = 0

    def log_timeout_delivery(self, task_id, ran_s=None):
        pass  # no model, so nothing for the delivery flow

    async def run(self, task, emit, **_kw):
        first = task["instruction"].splitlines()[0]
        self.started.append(first)
        self.peak = max(self.peak, len(self.manager.running))
        if first.startswith("hang"):
            await asyncio.Event().wait()
        if first.startswith("fail"):
            raise TaskFailed("it broke")
        if first.startswith("over"):  # over its limit with a conclusion, or without one (ADR 0103)
            raise OverLimit("" if "bare" in first else f"partial: {first}", "Reached the limit of 3 steps.")
        if first.startswith("slow"):
            await asyncio.sleep(0.2)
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


# -- batches -----------------------------------------------------------------------
async def test_independent_tasks_start_together(db, tmp_path):
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [{"prompt": "hang a"}, {"prompt": "hang b"}, {"prompt": "hang c"}])
    assert len(ids) == 3 and all(i.startswith("rcpt_") for i in ids)
    await until(lambda: len(agent.started) == 3)  # all three at the same time, nothing waited for
    assert sorted(agent.started) == ["hang a", "hang b", "hang c"] and len(tm.running) == 3
    await tm.stop()


async def test_execute_returns_at_once_and_wait_collects_everything(db, tmp_path):
    tm, _ = await scripted(db)
    text, is_error = await tm.tools.call(
        "submit_tasks", {"tasks": [{"prompt": "slow a", "description": "first"}, {"prompt": "slow b"}],
                          "cwd": str(tmp_path)})
    assert not is_error and "Started 2 tasks" in text and "[0] " in text and "[1] " in text
    ids = ids_of(text)
    assert all(tm.get(i)["status"] in ("queued", "running") for i in ids)  # nothing was waited for
    out, is_error = await tm.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert not is_error and out.startswith("2 of 2 tasks finished.")
    assert out.index(ids[0]) < out.index(ids[1])  # in the order asked for
    assert "done: slow a" in out and "done: slow b" in out
    assert db.one("SELECT title, source FROM sessions WHERE id = ?", (tm.get(ids[0])["session_id"],)) == {
        "title": "first", "source": "mcp"}
    await tm.stop()


async def test_dependent_task_waits_and_receives_the_result(db, tmp_path):
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [
        {"prompt": "slow survey"}, {"prompt": "slow other"},
        {"prompt": "write report", "dependsOn": [0, 1]},
    ])
    status, _ = await tm.tools.call("status", {"ids": [ids[2]]})
    assert "status: queued" in status and f"waiting_for: {ids[0]}, {ids[1]}" in status
    await until(lambda: len(tm.running) == 2)
    assert "write report" not in agent.started  # held while its prerequisites run
    out, _ = await tm.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert out.startswith("3 of 3 tasks finished.")
    assert agent.started[-1] == "write report"
    instruction = tm.get(ids[2])["instruction"]
    assert instruction.startswith("write report\n\n<prerequisite_results>")
    assert f'<task index="0" id="{ids[0]}">\ndone: slow survey\n</task>' in instruction
    assert f'<task index="1" id="{ids[1]}">\ndone: slow other\n</task>' in instruction
    await tm.stop()


async def test_failed_prerequisite_skips_everything_behind_it(db, tmp_path):
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [
        {"prompt": "fail first"}, {"prompt": "second", "dependsOn": [0]},
        {"prompt": "third", "dependsOn": [1]}, {"prompt": "unrelated"},
    ])
    out, is_error = await tm.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert not is_error and out.startswith("4 of 4 tasks finished.")
    assert [tm.get(i)["status"] for i in ids] == ["failed", "cancelled", "cancelled", "succeeded"]
    assert f"Skipped: it depends on task [0] ({ids[0]}), which ended as failed." in out
    assert f"Skipped: it depends on task [1] ({ids[1]}), which ended as cancelled." in out
    assert "second" not in agent.started and "third" not in agent.started
    await tm.stop()


async def test_an_over_limit_prerequisite_hands_on_its_conclusion(db, tmp_path):
    """ADR 0103: a prerequisite over its limit with a conclusion lets the tasks
    behind it start, marked as partial; one without a conclusion skips them."""
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [
        {"prompt": "over survey"}, {"prompt": "next", "dependsOn": [0]},
        {"prompt": "over bare"}, {"prompt": "skipped", "dependsOn": [2]},
    ])
    out, _ = await tm.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert [tm.get(i)["status"] for i in ids] == ["over_limit", "succeeded", "over_limit", "cancelled"]
    assert "status: over_limit\n\npartial: over survey\n\nReached the limit of 3 steps." in out
    instruction = tm.get(ids[1])["instruction"]
    assert f'<task index="0" id="{ids[0]}" status="over_limit">\npartial: over survey\n</task>' in instruction
    assert "its result is a partial conclusion" in instruction
    assert f"Skipped: it depends on task [2] ({ids[2]}), which ended as over_limit." in out
    assert "skipped" not in agent.started
    await tm.stop()


async def test_wait_times_out_and_cancel_skips_dependents(db, tmp_path):
    tm, _ = await scripted(db)
    ids = await execute(tm, tmp_path, [{"prompt": "hang"}, {"prompt": "after", "dependsOn": [0]}, {"prompt": "quick"}])
    out, is_error = await tm.tools.call("wait", {"ids": ids, "timeout_s": 0.3})
    assert not is_error and out.startswith("1 of 3 tasks finished.")
    assert f"Still unfinished: {json.dumps(ids[:2])}" in out and "done: quick" in out
    out, is_error = await tm.tools.call("cancel", {"ids": [ids[0]]})
    assert not is_error and "status: cancelled" in out
    await until(lambda: tm.get(ids[1])["status"] == "cancelled")
    assert "Skipped" in tm.get(ids[1])["error"]
    await tm.stop()


def test_terminal_status_is_spelled_out_before_offering_a_conclusion():
    """An over-limit child brings a partial conclusion; a cancelled one only a
    report, which the prompt offers after cancel (ADR 0103)."""
    delegation = DEFAULT_MODE_PROMPTS["delegation"]
    assert "ends as over_limit with a conclusion" in delegation and "partial account" in delegation
    assert "`wait` still lists ids as unfinished" in delegation
    assert "call `mcp__mrouteagent__cancel`" in delegation
    assert "then call `mcp__mrouteagent__generate_conclusion`" in delegation
    assert "timeout" not in delegation and "timed out" not in delegation
    assert "succeeded/failed/over_limit/cancelled is final" in DEFAULT_TOOL_DESCRIPTIONS["wait"]
    assert "over_limit" in DEFAULT_TOOL_DESCRIPTIONS["status"]
    assert "cancelled, failed, or over_limit without a conclusion" in DEFAULT_TOOL_DESCRIPTIONS["generate_conclusion"]
    assert "generate_report" not in delegation and "a report" not in delegation
    assert "report" not in DEFAULT_TOOL_DESCRIPTIONS["generate_conclusion"]


def test_submit_tasks_has_no_timeout_parameter(db):
    schemas = input_schemas(db)
    task_fields = schemas["submit_tasks"]["properties"]["tasks"]["items"]["properties"]
    assert "timeout_s" not in task_fields
    assert "timeout_s" in schemas["wait"]["properties"]  # waiting still has its own limit


def test_submit_tasks_prompt_parameter_points_at_the_tool_description(db):
    """The layout is written once, in the tool description; the parameter says the
    prompt must be self-contained and points there instead of repeating it."""
    schemas = input_schemas(db)
    text = schemas["submit_tasks"]["properties"]["tasks"]["items"]["properties"]["prompt"]["description"]
    assert "Must be self-contained" in text and "tool description" in text
    assert not any(h in text for h in ("## Task and deliverable", "## Current state",
                                       "## Files and locations", "## Work requirements",
                                       "## Conclusion", "`path:12`"))


async def test_legacy_timeout_argument_does_not_pin_a_task_limit(db, tmp_path, monkeypatch):
    import mrouteagent.tasks as tasks_module
    monkeypatch.setattr(tasks_module, "WRAP_UP_GRACE_S", 0)  # `hang` never wraps up: only the hard stop ends it
    db.set_setting("task_timeout_s", 0.1)
    db.set_setting("command_timeout_max_s", 0)
    tm, _ = await scripted(db)
    out, is_error = await tm.tools.call(
        "submit_tasks", {"tasks": [{"prompt": "hang a", "timeout_s": 5}], "cwd": str(tmp_path)})
    assert not is_error, out
    (receipt,) = ids_of(out)
    assert db.get_task(receipt)["timeout_s"] is None
    await until(lambda: db.get_task(receipt)["status"] == "over_limit")
    await tm.stop()


async def test_wait_timeout_uses_the_command_timeout_settings(db, monkeypatch):
    """`wait` shares bash's default and cap, in its behaviour and its schemas."""
    db.set_setting("command_timeout_s", 7)
    db.set_setting("command_timeout_max_s", 9)
    settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
    assert "7s default" in tool_descriptions(db)["wait"] and "max 9s" in tool_descriptions(db)["wait"]
    assert "7s default" in input_schemas(db)["wait"]["properties"]["timeout_s"]["description"]
    tm, _ = await scripted(db)
    seen = []
    original = tm.wait_all

    async def capture(ids, timeout, waiter=None):
        seen.append(timeout)
        return await original(ids, 0.01, waiter)

    monkeypatch.setattr(tm, "wait_all", capture)
    for timeout in (None, 999):
        args = {"ids": ["rcpt_nope"]}
        if timeout is not None:
            args["timeout_s"] = timeout
        await tm.tools.call("wait", args, settings=settings)
    assert seen == [7.0, 9.0]
    for bad in (0, -1, "x", True, float("nan")):
        out, is_error = await tm.tools.call(
            "wait", {"ids": ["rcpt_nope"], "timeout_s": bad}, settings=settings)
        assert is_error and "positive number" in out
    await tm.stop()


async def test_bad_batches_are_rejected_before_anything_starts(db, tmp_path):
    tm, agent = await scripted(db)
    cwd = str(tmp_path)
    for args, message in [
        ({"tasks": [], "cwd": cwd}, "non-empty array"),
        ({"tasks": [{"prompt": " "}], "cwd": cwd}, "tasks[0].prompt must not be empty"),
        ({"tasks": [{"prompt": "a", "dependsOn": [0]}], "cwd": cwd}, "cannot depend on itself"),
        ({"tasks": [{"prompt": "a", "dependsOn": [3]}], "cwd": cwd}, "names index 3"),
        ({"tasks": [{"prompt": "a", "dependsOn": [1]}, {"prompt": "b", "dependsOn": [0]}], "cwd": cwd}, "cycle"),
        ({"tasks": [{"prompt": "x"}] * 21, "cwd": cwd}, "At most 20 tasks"),
        ({"tasks": [{"prompt": "a"}]}, "`cwd` is required"),
        ({"tasks": [{"prompt": "a"}], "cwd": str(tmp_path / "missing")}, "existing directory"),
    ]:
        text, is_error = await tm.tools.call("submit_tasks", args)
        assert is_error and message in text, text
    assert db.all("SELECT id FROM tasks") == [] and agent.started == []
    # a model that sends the array as a JSON string still gets its batch
    text, is_error = await tm.tools.call(
        "submit_tasks", {"tasks": json.dumps([{"prompt": "a"}, {"prompt": "b", "dependsOn": [0]}]), "cwd": cwd})
    assert not is_error and len(ids_of(text)) == 2
    await tm.stop()


async def test_held_task_survives_a_restart(db, tmp_path):
    tm, _ = await scripted(db)
    db.set_setting("max_concurrency", 1)
    blocker = (await execute(tm, tmp_path, [{"prompt": "hang"}]))[0]
    ids = await execute(tm, tmp_path, [{"prompt": "first"}, {"prompt": "second", "dependsOn": [0]}])
    await tm.stop()  # `first` is still queued behind the blocker, `second` is held
    assert db.get_task(blocker)["status"] == "failed"
    assert [db.get_task(i)["status"] for i in ids] == ["queued", "queued"]
    tm2, agent2 = await scripted(db)
    out, _ = await tm2.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert out.startswith("2 of 2 tasks finished.") and agent2.started == ["first", "second"]
    assert "done: first" in tm2.get(ids[1])["instruction"]
    await tm2.stop()


# -- a turn of this service uses the same tools ---------------------------------------
def router(final="all in"):
    """An LLM for one chat turn that runs a batch, plus its children."""
    def respond(body):
        messages = body["messages"]
        tool_results = [m for m in messages if m["role"] == "tool"]
        if mcp("submit_tasks") not in tool_names(body):  # a child: it has no task tools
            return sse("child says: " + messages[1]["content"].splitlines()[0])
        if not tool_results:
            return sse(tool_calls=[{"name": mcp("submit_tasks"), "arguments": {"tasks": [
                {"prompt": "look at a", "description": "a"}, {"prompt": "look at b"},
                {"prompt": "combine", "dependsOn": [0, 1]}]}}])
        if len(tool_results) == 1:
            return sse(tool_calls=[{"name": mcp("wait"), "arguments": {"ids": ids_of(tool_results[0]["content"])}}])
        return sse(final)
    return respond


async def test_chat_turn_runs_a_batch_and_collects_it(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [router()]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path), source="chat", title="chat")
    receipt = tm.send(sid, "split this up")
    task = await tm.wait(receipt, 10)
    assert task["status"] == "succeeded" and task["result"] == "all in"
    children = db.all("SELECT t.* FROM tasks t JOIN sessions s ON t.session_id = s.id "
                      "WHERE s.source = 'subtask' ORDER BY t.created_at")
    assert [c["status"] for c in children] == ["succeeded"] * 3
    assert all(c["cwd"] == str(tmp_path) for c in children)  # the turn's directory, no cwd passed
    assert "child says: look at a" in children[2]["instruction"]  # the dependent got the results
    outputs = [e["data"]["output"] for e in db.list_events(receipt) if e["type"] == "tool_result"]
    assert "3 of 3 tasks finished." in outputs[1] and "child says: combine" in outputs[1]
    types_ = [e["type"] for e in db.list_events(receipt)]
    assert types_.count("subtask_spawned") == 3 and types_.count("subtask_finished") == 3
    await tm.stop()


async def test_only_top_level_turns_get_the_task_tools(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    six = [mcp(n) for n in ("submit_tasks", "wait", "status", "cancel", "generate_conclusion", "send_message")]
    await tm.wait(tm.send(tm.create_session(str(tmp_path)), "chat message"), 5)
    await tm.wait(tm.submit("panel task", str(tmp_path), "panel", source="panel"), 5)
    (mcp_task,) = await execute(tm, tmp_path, [{"prompt": "from an mcp caller"}])
    await tm.wait(mcp_task, 5)
    chat, panel, delegated = fake.requests
    assert tool_names(chat)[-6:] == six
    # delegation stops at one level and starts in a conversation only: no
    # AgentTask, the panel's included, may start AgentTasks (ADR 0035)
    assert not set(six) & set(tool_names(delegated)) and not set(six) & set(tool_names(panel))
    assert "<parallel_tasks>" not in panel["messages"][0]["content"]
    assert "<parallel_tasks>" in chat["messages"][0]["content"]
    assert "<parallel_tasks>" not in delegated["messages"][0]["content"]
    # the model sees the same definitions an MCP caller does, under MCP tool names
    async with Client(McpFace(db, tm).server) as client:
        listed = {mcp(t.name): (t.description, t.input_schema) for t in (await client.list_tools()).tools}
    assert list(listed) == ["mcp__mrouteagent__submit_tasks", "mcp__mrouteagent__wait", "mcp__mrouteagent__status",
                            "mcp__mrouteagent__cancel", "mcp__mrouteagent__generate_conclusion",
                            "mcp__mrouteagent__send_message"]
    offered = {c["function"]["name"]: (c["function"]["description"], c["function"]["parameters"])
               for c in chat["tools"] if c["function"]["name"] in six}
    assert offered == listed
    await tm.stop()


class DelegatingAgent(ScriptAgent):
    """A chat turn that starts children and then either waits for them or ends."""

    def __init__(self, wait: bool, prompts=("slow child", "hang child")):
        super().__init__()
        self.wait = wait
        self.prompts = prompts

    async def run(self, task, emit, **_kw):
        if (task.get("mode") or "task") != "chat":
            return await super().run(task, emit)
        text, _ = await self.manager.tools.call(
            "submit_tasks", {"tasks": [{"prompt": p} for p in self.prompts]},
            cwd=task["cwd"], parent=task)
        ids = ids_of(text)
        if self.wait:
            out, _ = await self.manager.tools.call("wait", {"ids": ids[:1], "timeout_s": 5}, parent=task)
            return out
        return "left without waiting"


async def test_waiting_turn_gives_up_its_slot(db, tmp_path):
    db.set_setting("max_concurrency", 1)
    agent = DelegatingAgent(wait=True)
    tm = TaskManager(db, agent)
    await tm.start()
    parent = tm.send(tm.create_session(str(tmp_path), source="chat"), "go")
    task = await tm.wait(parent, 5)  # with one slot, the child could never start if the waiting turn kept it
    assert task["status"] == "succeeded" and "done: slow child" in task["result"]
    await tm.stop()


async def test_ending_turn_leaves_its_unfinished_tasks_for_later(db, tmp_path):
    """A turn that answers before its children finish must not take them down:
    their results are still collectable by id from a later turn."""
    agent = DelegatingAgent(wait=False, prompts=("slow child", "slow child 2"))
    tm = TaskManager(db, agent)
    await tm.start()
    parent = tm.send(tm.create_session(str(tmp_path), source="chat"), "go")
    assert (await tm.wait(parent, 5))["result"] == "left without waiting"
    children = lambda: db.all("SELECT t.* FROM tasks t JOIN sessions s ON t.session_id = s.id WHERE s.source = 'subtask' ORDER BY t.created_at")
    await until(lambda: len(children()) == 2)
    ids = [c["id"] for c in children()]
    assert [db.get_task(i)["status"] for i in ids] == ["running", "running"]
    # The parent's turn is over, but the ids from its history still work.
    out, is_error = await tm.tools.call("status", {"ids": ids}, parent=db.get_task(parent))
    assert not is_error and "2 of 2 tasks finished." not in out
    await until(lambda: all(db.get_task(i)["status"] == "succeeded" for i in ids))
    out, is_error = await tm.tools.call("status", {"ids": ids}, parent=db.get_task(parent))
    assert not is_error and "2 of 2 tasks finished." in out
    assert "done: slow child" in out and "done: slow child 2" in out
    await tm.stop()


async def test_cancelling_a_turn_still_cancels_its_children(db, tmp_path):
    """An explicit stop is different from finishing: it takes the children down."""

    class HangingDelegator(DelegatingAgent):
        async def run(self, task, emit, **_kw):
            if (task.get("mode") or "task") != "chat":
                return await ScriptAgent.run(self, task, emit)
            text, _ = await self.manager.tools.call(
                "submit_tasks", {"tasks": [{"prompt": "hang child"}, {"prompt": "hang child 2"}]},
                cwd=task["cwd"], parent=task)
            assert ids_of(text)
            await asyncio.Event().wait()

    tm = TaskManager(db, HangingDelegator(wait=False))
    await tm.start()
    parent = tm.send(tm.create_session(str(tmp_path), source="chat"), "go")
    await until(lambda: len(tm.running) == 3)  # parent plus both children
    tm.cancel(parent)
    assert (await tm.wait(parent, 5))["status"] == "cancelled"
    children = lambda: db.all("SELECT status FROM tasks t JOIN sessions s ON t.session_id = s.id WHERE s.source = 'subtask'")
    await until(lambda: [c["status"] for c in children()] == ["cancelled", "cancelled"])
    await tm.stop()


def test_panel_is_told_both_names_of_the_task_tools(tmp_path):
    from starlette.testclient import TestClient
    from mrouteagent.app import State, create_app
    state = State(tmp_path / "data.db")
    with TestClient(create_app(state)) as client:
        meta = client.get("/api/meta").json()
        assert meta["task_tools"] == [
            {"name": "submit_tasks", "model_name": "mcp__mrouteagent__submit_tasks"}, {"name": "wait", "model_name": "mcp__mrouteagent__wait"},
            {"name": "status", "model_name": "mcp__mrouteagent__status"}, {"name": "cancel", "model_name": "mcp__mrouteagent__cancel"},
            {"name": "generate_conclusion", "model_name": "mcp__mrouteagent__generate_conclusion"},
            {"name": "send_message", "model_name": "mcp__mrouteagent__send_message"}]
        # they are MCP tools, so neither the built-in tool list nor the downstream servers have them
        names = [t["name"] for t in meta["builtin_tools"]]
        assert "read" in names and not any("submit_task" in n for n in names)
        assert client.get("/api/downstream").json() == []


async def test_task_tools_follow_the_sub_agents_switch_alone(db, tmp_path):
    """Only a conversation's sub-agents switch (`tasks`) decides its task tools
    and the parallel-tasks section; the MCP switches are about downstream
    servers alone (ADR 0014, revised)."""
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))

    def switches(**changes):
        options = {**json.loads(db.get_session(sid)["options"] or "{}"), **changes}
        db.execute("UPDATE sessions SET options = ? WHERE id = ?", (json.dumps(options), sid))
        db.mark_prompt_snapshot_stale(sid)  # the API marks the snapshot when switches are saved (ADR 0110)

    await tm.wait(tm.send(sid, "with the tools"), 5)
    switches(project_mcp=False, system_mcp=False)  # both MCP switches off, sub-agents on
    await tm.wait(tm.send(sid, "mcp off"), 5)
    switches(tasks=False)
    await tm.wait(tm.send(sid, "without them"), 5)
    await tm.wait(tm.submit("panel task", str(tmp_path), "panel", source="panel"), 5)
    on, mcp_off, off, panel = fake.requests
    for request in (on, mcp_off):
        assert mcp("submit_tasks") in tool_names(request) and "<parallel_tasks>" in request["messages"][0]["content"]
    for request in (off, panel):  # sub-agents off, and any AgentTask: no tools, no prompt section
        assert not {mcp(n) for n in ("submit_tasks", "wait", "status", "cancel", "generate_conclusion",
                                     "send_message")} & set(tool_names(request))
        assert "<parallel_tasks>" not in request["messages"][0]["content"]
    # the MCP endpoint for other agents is a separate switch and keeps working
    async with Client(McpFace(db, tm).server) as client:
        assert [t.name for t in (await client.list_tools()).tools][0] == "submit_tasks"
    await tm.stop()


async def test_restart_does_not_inject_prerequisites_twice(db, tmp_path):
    """A queued dependent that already has its injected results must survive a
    restart with exactly one <prerequisite_results> block (issue: dependsOn)."""
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [{"prompt": "slow first"}, {"prompt": "second", "dependsOn": [0]}])
    # The prerequisite succeeded and the dependent was injected, but hold it in
    # the queue by filling the single slot with a different task before _pump
    # dequeues it; a restart must not inject a second copy.
    db.set_setting("max_concurrency", 1)
    blocker = (await execute(tm, tmp_path, [{"prompt": "hang"}]))[0]
    await until(lambda: db.get_task(ids[0])["status"] == "succeeded")
    assert db.get_task(ids[1])["instruction"].count("<prerequisite_results>") == 1
    assert db.get_task(ids[1])["status"] == "queued"
    await tm.stop()
    tm2, agent2 = await scripted(db)
    await tm2.start()
    await until(lambda: agent2.started and agent2.started[-1] == "second")
    assert db.get_task(ids[1])["instruction"].count("<prerequisite_results>") == 1
    assert "<task index=\"0\"" in db.get_task(ids[1])["instruction"]
    await tm2.stop()


async def test_restart_settles_dependent_of_task_that_ended_while_down(db, tmp_path):
    """A running prerequisite is failed on restart; its dependent must not stay
    queued forever, but must be skipped with the normal reason (issue: dependsOn)."""
    tm, agent = await scripted(db)
    ids = await execute(tm, tmp_path, [{"prompt": "hang"}, {"prompt": "after", "dependsOn": [0]}])
    await until(lambda: tm.get(ids[0])["status"] == "running")
    await tm.stop()
    tm2, agent2 = await scripted(db)
    await tm2.start()
    out, _ = await tm2.tools.call("wait", {"ids": ids, "timeout_s": 5})
    assert out.startswith("2 of 2 tasks finished.")
    assert tm2.get(ids[0])["status"] == "failed"
    assert tm2.get(ids[1])["status"] == "cancelled"
    assert "Skipped" in tm2.get(ids[1])["error"]
    assert "after" not in agent2.started
    await tm2.stop()
