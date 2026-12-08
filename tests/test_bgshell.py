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


# -- the completion delivery (ADR 0114) ---------------------------------------

@pytest.fixture
def deliveries(monkeypatch):
    """Every delivery message the tests' hook saw: (session_id, text, kwargs)."""
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(bgshell, "deliver", lambda sid, text, **kw: seen.append((sid, text, kw)))
    return seen


@pytest.fixture
def trio_on():
    """The trio with the notify parameter available (ADR 0114)."""
    tools = bgshell.background_tools({}, notify=True)
    if not tools:
        pytest.skip("no shell on this platform can run in the background")
    by_name = {t.name: t for t in tools}
    prefix = tools[0].name[:-len("_background")]
    return (by_name[f"{prefix}_background"], by_name[f"{prefix}_output"], by_name[f"{prefix}_kill"], prefix)


async def test_notify_delivers_once_on_exit(trio_on, tmp_path, deliveries):
    start, query, kill, prefix = trio_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "hello-bg"), "notify": True}, ctx)
    bid = out.splitlines()[0]
    assert "sent back into this conversation" in out  # the launch says so at once
    await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert len(deliveries) == 1
    sid, text, kw = deliveries[0]
    assert sid == "s_test" and kw.get("caller") == bgshell.DELIVERY_CALLER
    assert bid in text and "exited with code 0" in text and "hello-bg" in text
    assert "echo" not in text  # the command itself is not echoed back
    await kill.handler({"id": bid}, ctx)  # already ended: no second delivery
    assert len(deliveries) == 1


async def test_no_notify_never_delivers(trio_on, tmp_path, deliveries):
    start, query, kill, prefix = trio_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "plain")}, ctx)
    bid = out.splitlines()[0]
    assert "sent back" not in out
    await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert deliveries == []


async def test_kill_delivers_the_end(trio_on, tmp_path, deliveries):
    start, query, kill, prefix = trio_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _linger(prefix), "notify": True}, ctx)
    bid = out.splitlines()[0]
    await kill.handler({"id": bid}, ctx)
    assert len(deliveries) == 1
    sid, text, _ = deliveries[0]
    assert bid in text and "killed" in text


async def test_a_person_kill_delivers_too(trio_on, tmp_path, deliveries):
    start, query, kill, prefix = trio_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "from-above"), "notify": True}, ctx)
    bid = out.splitlines()[0]
    await bgshell.kill("s_test", bid)
    assert len(deliveries) == 1
    assert "from-above" in deliveries[0][1]


async def test_notify_without_the_switch_is_rejected(trio, tmp_path, deliveries):
    start, query, kill, prefix = trio
    assert "notify" not in start.parameters["properties"]  # the schema hides it
    ctx = _ctx(tmp_path)
    with pytest.raises(ToolError, match="does not take notify"):
        await start.handler({"command": _echo(prefix, "nope"), "notify": True}, ctx)
    assert deliveries == []  # nothing was started, nothing was delivered
    assert "notify" in bgshell.background_tools({}, notify=True)[0].parameters["properties"]


async def test_kill_session_leaves_no_delivery(trio_on, tmp_path, deliveries):
    start, query, kill, prefix = trio_on
    ctx = _ctx(tmp_path)
    await start.handler({"command": _linger(prefix), "notify": True}, ctx)
    await bgshell.kill_session("s_test")  # the session is gone; nobody is left to wake
    assert deliveries == []


def test_prompt_section_carries_the_delivery_bullet():
    names = ["read", "bash_background", "bash_output", "bash_kill"]
    assert "notify" not in bgshell.prompt_section(names)
    text = bgshell.prompt_section(names, notify=True)
    assert "`notify: true`" in text and "sent back into this conversation" in text


def _agent_tools(agent, session, settings, tmp_path):
    ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
    return agent.toolset(session, settings, ctx)[0]


async def test_the_switches_gate_notify(db, tmp_path):
    """A chat turn has notify when its scheduled-task switch is on; a task turn
    always does, behind the task setting that already gates the trio (ADR 0114).
    A stray parameter comes back as a tool error, not a started shell."""
    agent = _agent(db)
    settings = dict(DEFAULT_SETTINGS)
    chat = {"source": "chat", "options": json.dumps({})}
    quiet = {"source": "chat", "options": json.dumps({"schedules": False})}
    task = {"source": "mcp", "options": json.dumps({})}
    prefix = next(n for n in _agent_tools(agent, chat, settings, tmp_path) if n.endswith("_background"))
    prefix = prefix[:-len("_background")]

    async def start_with(row, notify=True):
        ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
        handlers, _ = agent.toolset(row, settings, ctx)
        return await handlers[f"{prefix}_background"]({"command": _echo(prefix, "x"), "notify": notify})

    out = (await start_with(chat))[0]  # schedules on: the parameter is there
    assert out.startswith("bg_") and "sent back into this conversation" in out
    err = (await start_with(quiet))[0]  # the scheduled-task switch is off
    assert not err.startswith("bg_") and "does not take notify" in err
    out = (await start_with(task))[0]  # a task turn: always available
    assert out.startswith("bg_") and "sent back into this conversation" in out
