"""Background shell tools (ADR 0026): start, incremental query, kill, the
per-session cap, the switches, and the prompt's {background_funs} section."""

import asyncio
import json
import random
import re
import shutil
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


# -- exec_run_then: a program file that carries on when it ends (ADR 0119) ---

@pytest.fixture
def deliveries(monkeypatch):
    """Every delivery message the tests' hook saw: (session_id, text, kwargs)."""
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(bgshell, "deliver", lambda sid, text, **kw: seen.append((sid, text, kw)))
    return seen


@pytest.fixture
def exec_on():
    """The platform's background family with the exec tool:
    (start, query, kill, exec, prefix)."""
    tools = bgshell.background_tools({}, run_then=True)
    if not tools:
        pytest.skip("no shell on this platform can run in the background")
    by_name = {t.name: t for t in tools}
    prefix = tools[0].name[:-len("_background")]
    return (by_name[f"{prefix}_background"], by_name[f"{prefix}_output"], by_name[f"{prefix}_kill"],
            by_name["exec_run_then"], prefix)


def _py(tmp_path, body, name="prog.py"):
    p = tmp_path / name
    p.write_text(body)
    return str(p)


def _sh(tmp_path, body, name="prog.sh"):
    p = tmp_path / name
    p.write_text(body)
    return str(p)


needs_python = pytest.mark.skipif(
    shutil.which("python3") is None and shutil.which("python") is None,
    reason="no python on this machine")


async def _ended(bid: str, session: str = "s_test", timeout: float = 15) -> None:
    """Wait for a program to end without querying it: the delivery has gone out
    by the time its status is no longer running."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = bgshell._registry.get(session, {}).get(bid)
        if entry is None or entry.status != "running":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{bid} is still running")


async def test_exec_run_then_delivers_once_on_exit(exec_on, tmp_path, deliveries):
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    prog = _py(tmp_path, 'print("hello-exec")')
    out = await ex.handler({"program": prog, "continue_with": "把结果写进报告"}, ctx)
    bid = out.splitlines()[0]
    assert re.fullmatch(r"exec_python_\d+", bid)
    assert "comes back to you as a message" in out and "把结果写进报告" in out
    assert f"{prefix}_output" not in out and f"{prefix}_kill" not in out
    assert re.search(r"kill \d+", out)  # the launch carries the stop-it-sooner guidance
    await _ended(bid)  # it ended on its own; nobody polled it
    assert len(deliveries) == 1
    sid, text, kw = deliveries[0]
    assert sid == "s_test" and kw.get("caller") == bgshell.DELIVERY_CALLER
    assert text.startswith(f"[程序运行完成 {bid}]")
    assert "要接着做的事：把结果写进报告" in text
    assert "完成时间：" in text and "结果码：exited 0" in text
    assert "hello-exec" in text
    assert "print(" not in text  # the program source is not echoed back
    with pytest.raises(ToolError):  # the tools refuse exec ids even after the end
        await kill.handler({"id": bid}, ctx)
    assert len(deliveries) == 1  # one delivery, once


@needs_python
async def test_a_plain_background_shell_never_delivers(exec_on, tmp_path, deliveries):
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    out = await start.handler({"command": _echo(prefix, "plain")}, ctx)
    bid = out.splitlines()[0]
    assert "comes back to you as a message" not in out
    await query.handler({"id": bid, "wait_s": 10}, ctx)
    assert deliveries == []


@pytest.mark.skipif(bgshell.IS_WINDOWS, reason=".sh programs are POSIX-only")
async def test_an_exec_program_is_never_polled_nor_stopped_by_the_tools(exec_on, tmp_path, deliveries):
    """The query and kill tools refuse an exec id: the end delivers, and the
    model stops it sooner through the shell (ADR 0119). A person's kill on the
    panel still delivers."""
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    prog = _sh(tmp_path, "echo started-now; sleep 30")
    out = await ex.handler({"program": prog, "continue_with": "接着干"}, ctx)
    bid = out.splitlines()[0]
    assert re.fullmatch(r"exec_bash_\d+", bid)
    with pytest.raises(ToolError, match="never polled"):
        await query.handler({"id": bid}, ctx)
    with pytest.raises(ToolError, match=r"kill \d+"):
        await kill.handler({"id": bid}, ctx)
    assert deliveries == []  # the refused calls took nothing and delivered nothing
    await bgshell.kill("s_test", bid)  # a person stops it; the model still learns of the end
    assert len(deliveries) == 1
    text = deliveries[0][1]
    assert "started-now" in text and "结果码：killed" in text and "要接着做的事：接着干" in text


async def test_extension_and_platform_errors(exec_on, tmp_path):
    """The program type comes from the extension: unknown ones are refused
    before anything is spawned, and so are types the platform lacks."""
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    txt = tmp_path / "prog.txt"
    txt.write_text("x")
    with pytest.raises(ToolError, match="Unknown program type .txt"):
        await ex.handler({"program": str(txt), "continue_with": "x"}, ctx)
    noext = tmp_path / "prog"
    noext.write_text("x")
    with pytest.raises(ToolError, match="no extension"):
        await ex.handler({"program": str(noext), "continue_with": "x"}, ctx)
    if not bgshell.IS_WINDOWS:
        with pytest.raises(ToolError, match="PowerShell"):
            await ex.handler({"program": _py(tmp_path, "x", name="prog.ps1"), "continue_with": "x"}, ctx)
    else:
        with pytest.raises(ToolError, match="bash"):
            await ex.handler({"program": _py(tmp_path, "x", name="prog.sh"), "continue_with": "x"}, ctx)
    assert not bgshell._registry.get("s_test")  # nothing was started


@needs_python
async def test_kill_delivers_the_end(exec_on, tmp_path, deliveries):
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    prog = _py(tmp_path, 'print("from-above"); import time; time.sleep(30)')
    out = await ex.handler({"program": prog, "continue_with": "换个办法"}, ctx)
    bid = out.splitlines()[0]
    await bgshell.kill("s_test", bid)
    assert len(deliveries) == 1
    text = deliveries[0][1]
    assert bid in text and "结果码：killed" in text and "要接着做的事：换个办法" in text


@needs_python
async def test_notify_on_the_start_tool_is_rejected(exec_on, tmp_path, deliveries):
    """The old parameter is not silently ignored: a model that still says
    `notify` is told where the delivery went (ADR 0117)."""
    start, query, kill, ex, prefix = exec_on
    assert "notify" not in start.parameters["properties"]  # the schema hides it
    ctx = _ctx(tmp_path)
    with pytest.raises(ToolError, match="does not take `notify`"):
        await start.handler({"command": _echo(prefix, "nope"), "notify": True}, ctx)
    assert deliveries == [] and not bgshell._registry.get("s_test")


@needs_python
async def test_continue_with_is_required_and_bounded(exec_on, tmp_path, deliveries):
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    assert ex.parameters["required"] == ["program", "continue_with"]
    prog = _py(tmp_path, "print(1)")
    with pytest.raises(ToolError, match="`continue_with` is required"):
        await ex.handler({"program": prog}, ctx)
    with pytest.raises(ToolError, match="`continue_with` is required"):
        await ex.handler({"program": prog, "continue_with": "   "}, ctx)
    with pytest.raises(ToolError, match="at most 1000"):
        await ex.handler({"program": prog, "continue_with": "长" * 1001}, ctx)
    with pytest.raises(ToolError, match="`program`"):
        await ex.handler({"continue_with": "x"}, ctx)
    assert deliveries == [] and not bgshell._registry.get("s_test")  # nothing was started
    out = await ex.handler({"program": prog, "continue_with": "长" * 1000}, ctx)
    assert out.startswith("exec_")


@pytest.mark.skipif(bgshell.IS_WINDOWS, reason=".sh programs are POSIX-only")
async def test_kill_session_leaves_no_delivery(exec_on, tmp_path, deliveries):
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    await ex.handler({"program": _sh(tmp_path, "sleep 30"), "continue_with": "接着干"}, ctx)
    await bgshell.kill_session("s_test")  # the session is gone; nobody is left to wake
    assert deliveries == []


@needs_python
async def test_a_long_output_delivery_carries_the_full_path(exec_on, tmp_path, deliveries):
    """Output longer than what the delivery keeps is truncated in the message,
    with the full output file path attached (ADR 0119)."""
    start, query, kill, ex, prefix = exec_on
    ctx = _ctx(tmp_path)
    prog = _py(tmp_path, 'print("head-marker"); print("x" * 300_000); print("tail-marker")')
    out = await ex.handler({"program": prog, "continue_with": "看日志"}, ctx)
    bid = out.splitlines()[0]
    await _ended(bid)
    assert len(deliveries) == 1
    text = deliveries[0][1]
    assert "[full output: " in text and text.split("[full output: ", 1)[1].split("]")[0]
    assert "tail-marker" in text or "head-marker" in text  # the kept tail (or head) still shows
    assert text.count("x") < 300_000  # the middle was truncated, not echoed in full


def test_prompt_section_carries_the_exec_bullet():
    names = ["read", "bash_background", "bash_output", "bash_kill"]
    text = bgshell.prompt_section(names)
    assert "exec_run_then" not in text and "two ways" not in text  # poll path alone
    full = bgshell.prompt_section(names + ["exec_run_then"])
    assert "exec_run_then" in full and "`continue_with`" in full
    assert "two ways" in full and "Poll it" in full and "Run a program to completion" in full
    assert "kill" in full  # the exec path stops it through the shell, not the kill tool


def _agent_tools(agent, session, settings, tmp_path):
    ctx = ToolContext(cwd=str(tmp_path), settings=settings, task={"session_id": "s_x"})
    return agent.toolset(session, settings, ctx)[0]


async def test_the_switches_gate_exec(db, tmp_path):
    """A chat turn has the exec tool when its scheduled-task switch is on;
    a task turn always does, behind the task setting that already gates the
    trio (ADR 0117)."""
    agent = _agent(db)
    settings = dict(DEFAULT_SETTINGS)
    chat = {"source": "chat", "options": json.dumps({})}
    quiet = {"source": "chat", "options": json.dumps({"schedules": False})}
    task = {"source": "mcp", "options": json.dumps({})}
    assert "exec_run_then" in _agent_tools(agent, chat, settings, tmp_path)
    assert "exec_run_then" not in _agent_tools(agent, quiet, settings, tmp_path)
    assert "exec_run_then" in _agent_tools(agent, task, settings, tmp_path)
