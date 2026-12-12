"""Background shell tools (ADR 0026): start, incremental query, kill, the
per-session cap, the switches, and the prompt's {background_funs} section."""

import asyncio
import json
import random
import sys
import time

import pytest

from mrouteagent.agent import Agent, system_prompt
from mrouteagent.db import Database
from mrouteagent.defaults import DEFAULT_SETTINGS, DEFAULT_SYSTEM_PROMPT
from mrouteagent.scheduler import Scheduler
from mrouteagent.tools import ToolContext, ToolError
from mrouteagent.tools import bgshell

from conftest import FakeLLM


def _ctx(tmp_path, session="s_test"):
    return ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": session})


@pytest.fixture(autouse=True)
async def clean_registry():
    bgshell.reset()
    yield
    await bgshell.kill_all()


@pytest.fixture
def trio():
    """The platform's first background trio: (start, query, kill)."""
    tools = bgshell.background_tools({})
    if not tools:
        pytest.skip("no shell on this platform can run in the background")
    by_name = {t.name: t for t in tools}
    prefix = tools[0].name[:-len("_background")]
    return (by_name[f"{prefix}_background"], by_name[f"{prefix}_output"], by_name[f"{prefix}_kill"], prefix)


def _echo(prefix, text):
    return f"Write-Output {text}" if prefix == "powershell" else f"echo {text}"


def _linger(prefix, seconds=30):
    return f"Start-Sleep -Seconds {seconds}" if prefix == "powershell" else f"sleep {seconds}"


def _fail(prefix, code=3):
    if prefix == "powershell":
        return f"Write-Output before; exit {code}"
    return f"echo before; exit {code}"


async def test_start_returns_id_and_query_reports_exit(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "hello-bg")}, ctx)
    bid = out.splitlines()[0]
    assert bid.startswith("bg_")
    text = await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert "hello-bg" in text
    assert "exited with code 0" in text


async def test_query_is_incremental(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    two = "Write-Output one; Start-Sleep -Seconds 1; Write-Output two" if prefix == "powershell" \
        else "echo one; sleep 1; echo two"
    out = await start.handler({"command": two}, ctx)
    bid = out.splitlines()[0]
    first = await query.handler({"id": bid, "wait_s": 1}, ctx)
    assert "one" in first and "two" not in first
    second = await query.handler({"id": bid, "wait_s": 5}, ctx)
    assert "two" in second and "one" not in second  # the increment only
    third = await query.handler({"id": bid}, ctx)
    assert "exited with code 0" in third  # the record stays queryable


async def test_kill_stops_the_process_group(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    alive = f"{_echo(prefix, 'running-now')}; {_linger(prefix)}"
    out = await start.handler({"command": alive}, ctx)
    bid = out.splitlines()[0]
    text = await kill.handler({"id": bid}, ctx)  # no query first: the kill reports the output
    assert "running-now" in text and "[killed]" in text
    again = await query.handler({"id": bid}, ctx)
    assert "killed" in again


async def test_kill_an_ended_shell_reports_the_truth(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "done-soon")}, ctx)
    bid = out.splitlines()[0]
    await query.handler({"id": bid, "wait_s": 10}, ctx)
    text = await kill.handler({"id": bid}, ctx)
    assert "Already ended" in text


async def test_non_zero_exit_is_not_an_error(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _fail(prefix)}, ctx)
    bid = out.splitlines()[0]
    text = await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert "before" in text and "exited with code 3" in text


async def test_wait_s_reports_no_new_output(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _linger(prefix, 5)}, ctx)
    bid = out.splitlines()[0]
    text = await query.handler({"id": bid, "wait_s": 1}, ctx)
    assert "(no new output)" in text and "running" in text


async def test_unknown_and_foreign_ids(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    with pytest.raises(ToolError):
        await query.handler({"id": "bg_nope"}, ctx)
    out = await start.handler({"command": _echo(prefix, "mine")}, ctx)
    bid = out.splitlines()[0]
    other = _ctx(tmp_path, session="s_other")
    with pytest.raises(ToolError):
        await query.handler({"id": bid}, other)
    with pytest.raises(ToolError):
        await kill.handler({"id": bid}, other)


async def test_ten_per_session_cap(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    ids = []
    for _ in range(bgshell.MAX_PER_SESSION):
        out = await start.handler({"command": _linger(prefix)}, ctx)
        ids.append(out.splitlines()[0])
    with pytest.raises(ToolError, match="10 background shells"):
        await start.handler({"command": _linger(prefix)}, ctx)
    await kill.handler({"id": ids[0]}, ctx)  # one stopped, one more fits
    out = await start.handler({"command": _linger(prefix)}, ctx)
    assert out.startswith("bg_")


async def test_kill_session_clears_everything(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    await start.handler({"command": _linger(prefix)}, ctx)
    await start.handler({"command": _linger(prefix)}, ctx)
    assert len(bgshell._registry["s_test"]) == 2
    await bgshell.kill_session("s_test")
    assert "s_test" not in bgshell._registry
    with pytest.raises(ToolError):
        await query.handler({"id": "bg_anything"}, ctx)


# -- the switches and the prompt --------------------------------------------

def _agent(db):
    return Agent(db, Scheduler(db, random.Random(0)), None, FakeLLM({}).client())


def _tools_of(agent, session, settings, tmp_path):
    ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
    handlers, _ = agent.toolset(session, settings, ctx)
    return list(handlers)


def test_chat_switch_gates_the_tools(db, tmp_path):
    agent = _agent(db)
    settings = dict(DEFAULT_SETTINGS)
    on = {"source": "chat", "options": json.dumps({})}
    assert any(n.endswith("_background") for n in _tools_of(agent, on, settings, tmp_path))
    off = {"source": "chat", "options": json.dumps({"bash_bg": False})}
    assert not any(n.endswith("_background") for n in _tools_of(agent, off, settings, tmp_path))


def test_task_setting_gates_the_tools(db, tmp_path):
    agent = _agent(db)
    task = {"source": "mcp", "options": json.dumps({})}
    assert any(n.endswith("_background")
               for n in _tools_of(agent, task, dict(DEFAULT_SETTINGS), tmp_path))
    settings = dict(DEFAULT_SETTINGS, task_bash_background=False)
    assert not any(n.endswith("_background") for n in _tools_of(agent, task, settings, tmp_path))


async def test_query_zero_wait_returns_immediately(trio, tmp_path):
    start, query, kill, prefix = trio
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _linger(prefix, 3)}, ctx)
    bid = out.splitlines()[0]
    begun = time.monotonic()
    text = await query.handler({"id": bid}, ctx)  # omitted takes the current state at once
    assert "running" in text and time.monotonic() - begun < 1
    with pytest.raises(ToolError, match="positive number"):
        await query.handler({"id": bid, "wait_s": 0}, ctx)
    text = await query.handler({"id": bid, "wait_s": 5}, ctx)  # an explicit wait covers the exit
    assert "exited with code 0" in text


def test_query_wait_s_rules():
    """wait_s: omitted takes the state; a positive value is capped by settings."""
    query = next(t for t in bgshell.background_tools({}) if t.name.endswith("_output"))
    desc = query.parameters["properties"]["wait_s"]["description"]
    assert "omit it to take the current state" in desc and "max 600s" in desc
    custom = next(t for t in bgshell.background_tools({"command_timeout_max_s": 900})
                  if t.name.endswith("_output"))
    assert "max 900s" in custom.parameters["properties"]["wait_s"]["description"]
    assert "with no `wait_s` it takes what is there at once" in bgshell.prompt_section(
        ["bash_background", "bash_output", "bash_kill"])


def test_prompt_section(db, tmp_path):
    assert bgshell.prompt_section(["read", "bash"]) == ""
    text = bgshell.prompt_section(["read", "bash_background", "bash_output", "bash_kill"])
    assert "<background_shells>" in text and "bash_background" in text and "bash_output" in text
    text = bgshell.prompt_section(["powershell_background", "powershell_output", "powershell_kill"])
    assert "powershell_background" in text and "powershell_output" in text


def test_windows_gets_one_trio_only(monkeypatch):
    """On Windows the background tools follow powershell, even when WSL is
    there: never two background sets at once (ADR 0026)."""
    monkeypatch.setattr(bgshell, "IS_WINDOWS", True)  # the flag background_tools and _start read
    monkeypatch.setattr(bgshell, "find_powershell", lambda: "pwsh.exe")
    names = [t.name for t in bgshell.background_tools({})]
    assert names == ["powershell_background", "powershell_output", "powershell_kill"]


def test_prompt_fills_or_removes_the_variable(db, tmp_path):
    agent = _agent(db)
    with_bg = system_prompt(db, "task", str(tmp_path),
                            ["read", "bash_background", "bash_output", "bash_kill"])
    assert "<background_shells>" in with_bg and "{background_funs}" not in with_bg
    assert "<parallel_tools>" in with_bg and "bash_background" in with_bg
    # the background part of the general section is the warning plus the advice
    assert "background is not magic" in with_bg and "start it with `bash_background`" in with_bg
    assert "{parallel_background}" not in with_bg
    powershell = system_prompt(db, "task", str(tmp_path),
                              ["read", "powershell_background", "powershell_output", "powershell_kill"])
    assert "background is not magic" in powershell and "start it with `powershell_background`" in powershell
    without = system_prompt(db, "task", str(tmp_path), ["read", "bash"])
    assert "<background_shells>" not in without and "{background_funs}" not in without
    assert "<parallel_tools>" in without and "bash_background" not in without
    # with no background tool this turn, no background wording is left to read:
    # the warning goes with the advice it warns about, the rest of the section stays
    assert "background is not magic" not in without and "30 seconds" not in without
    assert "{parallel_background}" not in without
    assert "Send independent calls together in one response" in without
    assert "Do not parallelize steps that depend on one another" in without


def test_prompt_migration_adds_the_variable(db, tmp_path):
    old = DEFAULT_SYSTEM_PROMPT.replace("{shell}\n{background_funs}", "{shell}")
    assert "{background_funs}" not in old  # a prompt saved before ADR 0026
    db.set_setting("system_prompt", old)
    text = system_prompt(db, "task", str(tmp_path),
                         ["read", "bash_background", "bash_output", "bash_kill"])
    assert "<background_shells>" in text
    assert text.index("Shell: bash") < text.index("<background_shells>")  # after {shell}


# -- run_then: the start that carries on when the command ends (ADR 0117) ---

@pytest.fixture
def deliveries(monkeypatch):
    """Every delivery message the tests' hook saw: (session_id, text, kwargs)."""
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(bgshell, "deliver", lambda sid, text, **kw: seen.append((sid, text, kw)))
    return seen


@pytest.fixture
def then_on():
    """The platform's background family with the run_then tool:
    (start, query, kill, then, prefix)."""
    tools = bgshell.background_tools({}, run_then=True)
    if not tools:
        pytest.skip("no shell on this platform can run in the background")
    by_name = {t.name: t for t in tools}
    prefix = tools[0].name[:-len("_background")]
    return (by_name[f"{prefix}_background"], by_name[f"{prefix}_output"], by_name[f"{prefix}_kill"],
            by_name[f"{prefix}_run_then"], prefix)


async def _ended(bid: str, session: str = "s_test", timeout: float = 15) -> None:
    """Wait for a shell to end without querying it: the delivery has gone out
    by the time its status is no longer running."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = bgshell._registry.get(session, {}).get(bid)
        if entry is None or entry.status != "running":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{bid} is still running")


async def test_run_then_delivers_once_on_exit(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    out = await then.handler({"command": _echo(prefix, "hello-bg"),
                              "continue_with": "把结果写进报告"}, ctx)
    bid = out.splitlines()[0]
    assert bid.startswith("bg_") and "comes back to you as a message" in out
    assert "把结果写进报告" in out  # the launch repeats what will come back
    assert f"{prefix}_output" not in out  # a run_then shell is not polled
    await _ended(bid)  # it ended on its own; nobody polled it
    assert len(deliveries) == 1
    sid, text, kw = deliveries[0]
    assert sid == "s_test" and kw.get("caller") == bgshell.DELIVERY_CALLER
    assert bid in text and "要接着做的事：把结果写进报告" in text
    assert "结果码：exited 0" in text and "hello-bg" in text
    assert "echo" not in text and "Write-Output" not in text  # the command itself is not echoed back
    await kill.handler({"id": bid}, ctx)  # already ended: no second delivery
    assert len(deliveries) == 1


async def test_a_plain_background_shell_never_delivers(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "plain")}, ctx)
    bid = out.splitlines()[0]
    assert "comes back to you as a message" not in out
    await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert deliveries == []


async def test_a_run_then_shell_is_never_polled(then_on, tmp_path, deliveries):
    """The query tool refuses a shell started with the run_then tool: its end
    delivers, it is not polled (ADR 0117, revised 2026-12-12)."""
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    out = await then.handler({"command": _linger(prefix), "continue_with": "接着干"}, ctx)
    bid = out.splitlines()[0]
    with pytest.raises(ToolError, match="is never polled"):
        await query.handler({"id": bid}, ctx)
    assert deliveries == []  # the refused query took nothing and delivered nothing


async def test_kill_delivers_the_end(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    out = await then.handler({"command": _linger(prefix), "continue_with": "收尾"}, ctx)
    bid = out.splitlines()[0]
    await kill.handler({"id": bid}, ctx)
    assert len(deliveries) == 1
    sid, text, _ = deliveries[0]
    assert bid in text and "结果码：killed" in text and "要接着做的事：收尾" in text


async def test_a_person_kill_delivers_too(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    out = await then.handler({"command": f"{_echo(prefix, 'from-above')}; {_linger(prefix)}",
                              "continue_with": "换个办法"}, ctx)
    bid = out.splitlines()[0]
    await bgshell.kill("s_test", bid)
    assert len(deliveries) == 1
    text = deliveries[0][1]
    assert "from-above" in text and "结果码：killed" in text


async def test_notify_on_the_start_tool_is_rejected(then_on, tmp_path, deliveries):
    """The old parameter is not silently ignored: a model that still says
    `notify` is told where the delivery went (ADR 0117)."""
    start, query, kill, then, prefix = then_on
    assert "notify" not in start.parameters["properties"]  # the schema hides it
    ctx = _ctx(tmp_path)
    with pytest.raises(ToolError, match="does not take `notify`"):
        await start.handler({"command": _echo(prefix, "nope"), "notify": True}, ctx)
    assert deliveries == [] and not bgshell._registry.get("s_test")


async def test_continue_with_is_required_and_bounded(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    assert then.parameters["required"] == ["command", "continue_with"]
    with pytest.raises(ToolError, match="`continue_with` is required"):
        await then.handler({"command": _echo(prefix, "x")}, ctx)
    with pytest.raises(ToolError, match="`continue_with` is required"):
        await then.handler({"command": _echo(prefix, "x"), "continue_with": "   "}, ctx)
    with pytest.raises(ToolError, match="at most 1000"):
        await then.handler({"command": _echo(prefix, "x"), "continue_with": "长" * 1001}, ctx)
    assert deliveries == [] and not bgshell._registry.get("s_test")  # nothing was started
    out = await then.handler({"command": _echo(prefix, "x"), "continue_with": "长" * 1000}, ctx)
    assert out.startswith("bg_")


async def test_kill_session_leaves_no_delivery(then_on, tmp_path, deliveries):
    start, query, kill, then, prefix = then_on
    ctx = _ctx(tmp_path)
    await then.handler({"command": _linger(prefix), "continue_with": "接着干"}, ctx)
    await bgshell.kill_session("s_test")  # the session is gone; nobody is left to wake
    assert deliveries == []


def test_prompt_section_carries_the_run_then_bullet():
    names = ["read", "bash_background", "bash_output", "bash_kill"]
    text = bgshell.prompt_section(names)
    assert "run_then" not in text and "two ways" not in text  # poll path alone
    full = bgshell.prompt_section(names + ["bash_run_then"])
    assert "bash_run_then" in full and "`continue_with`" in full
    assert "come back into this conversation as a message" in full
    assert "two ways" in full and "Poll it" in full and "Run it to completion" in full
    assert "not queryable with bash_output" in full and "bash_kill still stops it" in full


def _agent_tools(agent, session, settings, tmp_path):
    ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
    return agent.toolset(session, settings, ctx)[0]


async def test_the_switches_gate_run_then(db, tmp_path):
    """A chat turn has the run_then tool when its scheduled-task switch is on;
    a task turn always does, behind the task setting that already gates the
    trio (ADR 0117)."""
    agent = _agent(db)
    settings = dict(DEFAULT_SETTINGS)
    chat = {"source": "chat", "options": json.dumps({})}
    quiet = {"source": "chat", "options": json.dumps({"schedules": False})}
    task = {"source": "mcp", "options": json.dumps({})}
    prefix = next(n for n in _agent_tools(agent, chat, settings, tmp_path) if n.endswith("_background"))
    prefix = prefix[:-len("_background")]

    async def start_with(row):
        ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
        handlers, _ = agent.toolset(row, settings, ctx)
        return handlers, await handlers[f"{prefix}_run_then"](
            {"command": _echo(prefix, "x"), "continue_with": "接着干"})

    handlers, out = await start_with(chat)  # schedules on: the tool is there
    assert f"{prefix}_run_then" in handlers
    assert out[0].startswith("bg_") and "comes back to you as a message" in out[0]

    quiet_handlers = _agent_tools(agent, quiet, settings, tmp_path)  # the switch is off
    assert f"{prefix}_run_then" not in quiet_handlers
    ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
    err = (await quiet_handlers[f"{prefix}_background"](
        {"command": _echo(prefix, "x"), "notify": True}))[0]
    assert not err.startswith("bg_") and "does not take `notify`" in err

    handlers, out = await start_with(task)  # a task turn: always available
    assert f"{prefix}_run_then" in handlers and out[0].startswith("bg_")
