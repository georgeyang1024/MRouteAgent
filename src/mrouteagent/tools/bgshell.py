"""Background shell tools (ADR 0026).

A long command does not have to hold the turn: `bash_background` (or
`powershell_background` on Windows) starts it and returns an id at once,
`bash_output` reports what it printed since the last query plus its state,
`bash_kill` stops the whole process group. The trio follows the platform's
own foreground shell (`shell_tools`): POSIX gets the bash names, Windows
the powershell ones — one set per platform, never two, so on Windows a
present WSL does not add a second background set.

A background shell belongs to its session. A conversation keeps it across
turns; a task session is one turn, so its shells die when the task ends;
deleting the session kills everything, and nothing survives a restart.

With `exec_run_then` (ADR 0119) a program file (.py, .sh/.bash on POSIX,
.ps1 on Windows) runs in the background with what to do once it ends:
when it ends, the service sends a message into the session — that
instruction, the id `exec_{type}_{pid}`, the result code and the new
output — through the same ordinary path a scheduled task's prompt takes,
so the conversation's next turn continues from it instead of the model
polling. An exec entry is never polled and the background tools refuse
it: to stop it sooner, the model runs `kill <pid>` with the shell tool;
a person's kill on the panel still stops it, and that end delivers too.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
import subprocess
import time
from datetime import datetime

from .base import Tool, ToolContext, ToolError
from ..winproc import hidden_creationflags
from .shell import (
    IS_WINDOWS, _Output, _PS_PREFIX, find_bash, find_powershell, kill_tree,
    resolve_wait_s, shell_timeout_note, tail_text,
)

log = logging.getLogger(__name__)

MAX_PER_SESSION = 10  # background shells running at once, per session
MAX_TRACKED = 40  # entries kept per session: running + recently ended records
_UNREPORTED_KEEP = 4 * 50 * 1024  # output not yet reported stays in memory
CONTINUE_MAX = 1000  # characters of `continue_with` (ADR 0117)

# Module-level registry: session id -> {bg id -> entry}. The service is one
# process; tests clear it between cases with reset().
_registry: dict[str, dict[str, "_Entry"]] = {}

# Told the session id whenever a shell starts or ends (activity.py sets it,
# ADR 0034); it must not raise.
on_change = None


def _changed(session_id: str) -> None:
    if on_change is not None:
        on_change(session_id)


# The caller name a delivery message carries in the task table: like a
# scheduled task's prompt, it is not a person speaking, so it does not count
# as an exchange (ADR 0063; ADR 0114).
DELIVERY_CALLER = "delivery"

# Set to TaskManager.send at wiring (app.py, ADR 0117): a run_then shell that
# ends sends its result into the session the ordinary way. It must not raise;
# unset, nothing is delivered.
deliver = None


def _deliver(entry: "_Entry", body: str | None = None) -> None:
    """Send one delivery for an exec entry that has just ended. One program
    delivers at most once. The delivery only copies what has not been reported
    yet: a query that comes before the message does must still see the output,
    so nothing is taken here (ADR 0117). A hook that is not wired, a session
    already gone (LookupError from send) — nothing of it may break the shell
    bookkeeping; anything else is logged, never raised."""
    if deliver is None or not entry.continue_with or entry.delivered:
        return
    entry.delivered = True
    if body is None:
        body = entry.peek()
    out = body or "(没有新的输出)"
    extra = ""
    if entry.out.total > len(entry.out.tail) and entry.out.path:
        extra = f"\n\n[full output: {entry.out.path}]"
    when = datetime.fromtimestamp(entry.ended_at or time.time()).strftime("%Y-%m-%d %H:%M:%S")
    text = (f"[程序运行完成 {entry.id}]\n"
            f"要接着做的事：{entry.continue_with}\n"
            f"完成时间：{when}\n"
            f"结果码：{entry.code()}\n\n{out}{extra}")
    try:
        deliver(entry.session_id, text, caller=DELIVERY_CALLER)
    except LookupError:
        pass  # the session is gone; nobody is left to wake
    except Exception:
        log.warning("Delivery of %s failed", entry.id, exc_info=True)


def reset() -> None:
    """Forget every entry (tests). Running processes are not killed: tests
    kill what they start themselves."""
    _registry.clear()


class _Entry:
    """One background shell or exec program: its process, its full output, and
    the part of it not reported yet."""

    __slots__ = ("id", "shell", "proc", "out", "pending", "pending_total",
                 "status", "returncode", "new_data", "pump", "stream_done",
                 "session_id", "command", "started_at", "ended_at",
                 "continue_with", "delivered")

    def __init__(self, bg_id: str, shell: str, proc: asyncio.subprocess.Process,
                 session_id: str = "", command: str = "", continue_with: str = "") -> None:
        self.id = bg_id
        self.shell = shell
        self.proc = proc
        self.session_id = session_id
        self.command = command  # as the model wrote it, for people to read (ADR 0034)
        self.started_at = time.time()
        self.ended_at: float | None = None
        self.out = _Output()
        self.pending = bytearray()  # output since the last query, capped
        self.pending_total = 0
        self.status = "running"  # running | exited | killed
        self.returncode: int | None = None
        self.new_data = asyncio.Event()
        self.pump: asyncio.Task | None = None
        self.stream_done = False  # the process closed its output (about to exit)
        self.continue_with = continue_with  # what to do once it ends (ADR 0117)
        self.delivered = False  # the delivery was sent; at most one per entry

    def describe(self) -> str:
        if self.status == "running":
            return "running"
        if self.status == "killed":
            return "killed"
        return f"exited with code {self.returncode}"

    def code(self) -> str:
        """The result code a delivery message carries: the name of the end and,
        for an exit, its number."""
        if self.status == "running":
            return "running"
        if self.status == "killed":
            return "killed"
        return f"exited {self.returncode}"

    def feed(self, chunk: bytes) -> None:
        self.out.feed(chunk)
        self.pending += chunk
        if len(self.pending) > _UNREPORTED_KEEP:
            del self.pending[: len(self.pending) - _UNREPORTED_KEEP]
        self.new_data.set()

    def _unreported(self) -> str:
        if not self.pending:
            return ""
        body, truncated, shown = tail_text(bytes(self.pending), len(self.pending))
        if truncated:
            note = f"showing the last {shown} lines of what it printed since the last query"
            if self.out.path:
                note += f"; the full output of the whole run: {self.out.path}"
            body += f"\n\n[Output truncated: {note}.]"
        return body

    def take(self) -> str:
        """The output since the last query, then forget it."""
        if not self.pending:
            return ""
        body = self._unreported()
        self.pending.clear()
        return body

    def peek(self) -> str:
        """The same text `take` would return, without forgetting it: a delivery
        copies the output, it does not take it (ADR 0117)."""
        return self._unreported()


async def _pump(entry: _Entry) -> None:
    """Move the process's output into the entry until the process ends."""
    proc = entry.proc
    assert proc.stdout is not None
    try:
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            entry.feed(chunk)
        entry.stream_done = True
        entry.new_data.set()
        await proc.wait()
        if entry.status == "running":  # a kill keeps its own status
            entry.status = "exited"
            entry.returncode = proc.returncode
            entry.ended_at = time.time()
            _changed(entry.session_id)
            _deliver(entry)  # an exec entry that ran to its own end delivers here
        entry.new_data.set()
    except asyncio.CancelledError:
        raise


async def _let_output_land(entry: "_Entry", seconds: float = 0.5) -> None:
    """A moment for output the command has already written to land, so a kill
    or a delivery carries what it actually printed rather than an empty tail."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while entry.status == "running" and not entry.pending and loop.time() < deadline:
        entry.new_data.clear()
        if entry.pending:
            break
        try:
            await asyncio.wait_for(entry.new_data.wait(), 0.2)
        except asyncio.TimeoutError:
            break


def _session_id(ctx: ToolContext) -> str:
    sid = (ctx.task or {}).get("session_id")
    if not sid:
        raise ToolError("Background shells belong to a session, but this turn has none.")
    return sid


def _entry(args: dict, ctx: ToolContext) -> _Entry:
    sid = _session_id(ctx)
    entry = _registry.get(sid, {}).get(str(args.get("id") or ""))
    if entry is None:
        raise ToolError(
            f"No background shell {args.get('id')!r} in this session. The id comes from "
            "the start tool's answer; a shell of another session is not visible here, "
            "and one that went with a deleted session is gone for good.")
    return entry


def _stop_hint(pid: int) -> str:
    """The stop-it-sooner guidance every exec-facing message carries (ADR 0119)."""
    return (f"To stop it sooner, run `kill {pid}` with the shell tool "
            "(on Windows: `taskkill /PID <pid> /F`).")


async def _register(argv: list[str], shell: str, ctx: ToolContext, command: str,
                    continue_with: str = "", stop_hint: str = "", etype: str = "") -> _Entry:
    """Spawn one entry in the session's working directory and register it: the
    per-session cap, the pruning of old records, the process-group setup and
    the pump are all here. `continue_with` non-empty makes it an exec entry
    (ADR 0119) with an `exec_{etype}_{pid}` id; empty gives a plain background
    command with a `bg_` id. `stop_hint` names how to free a slot when the cap
    is hit: the trio's stop tool, or a shell kill for an exec entry."""
    sid = _session_id(ctx)
    if not os.path.isdir(ctx.cwd):
        raise ToolError(f"Working directory does not exist: {ctx.cwd}")
    reg = _registry.setdefault(sid, {})
    alive = sum(1 for e in reg.values() if e.status == "running")
    if alive >= MAX_PER_SESSION:
        raise ToolError(
            f"This session already has {MAX_PER_SESSION} background shells running. "
            f"Stop one first: {stop_hint or 'use the stop tool'}.")
    # Make room: ended records beyond the cap are dropped, oldest first (the
    # registry dict keeps insertion order).
    ended = [k for k, v in reg.items() if v.status != "running"]
    while len(reg) >= MAX_TRACKED and ended:
        reg.pop(ended.pop(0), None)
    from .shell import child_env
    kwargs: dict = {"env": child_env(ctx)}
    if IS_WINDOWS:
        # ADR 0137: a hidden console, and the process group kill_tree targets.
        kwargs["creationflags"] = hidden_creationflags(group=True)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=ctx.cwd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kwargs,
        )
    except OSError as e:
        raise ToolError(f"Could not start {argv[0]}: {e}") from e
    if continue_with:
        entry = _Entry(f"exec_{etype}_{proc.pid}", shell, proc, sid, command, continue_with=continue_with)
    else:
        entry = _Entry("bg_" + secrets.token_hex(6), shell, proc, sid, command)
    reg[entry.id] = entry
    entry.pump = asyncio.create_task(_pump(entry), name=f"bgshell:{entry.id}")
    _changed(sid)
    return entry


async def _run_and_poll(argv: list[str], shell: str, query: str, stop: str, ctx: ToolContext,
                        command: str = "") -> str:
    """A plain background command: the reply names the query and stop tools."""
    entry = await _register(argv, shell, ctx, command or " ".join(argv),
                            stop_hint=f"use the {stop} tool")
    return (f"{entry.id}\n"
            f"It runs on its own now; the {query} tool reports its new output and state, "
            f"the {stop} tool stops it. It ends with this session.")


# How an extension maps to a program type (ADR 0119): python, bash or
# powershell. Anything else — including no extension — is refused.
PROGRAM_TYPES = {".py": "python", ".sh": "bash", ".bash": "bash", ".ps1": "powershell"}


def find_python() -> str:
    """The interpreter for `.py` programs: python3 where it exists, else python."""
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return "python3"


def _check_continue(continue_with) -> str:
    """`continue_with` is what the delivery carries back, so it must be there
    and within bounds (ADR 0117)."""
    if not isinstance(continue_with, str) or not continue_with.strip():
        raise ToolError(
            "`continue_with` is required: write what you will do once the command ends, "
            "for example what to do with its result. The delivery message carries it back "
            "to you together with the result.")
    if len(continue_with) > CONTINUE_MAX:
        raise ToolError(f"`continue_with` is {len(continue_with)} characters; at most "
                        f"{CONTINUE_MAX} are allowed.")
    return continue_with


async def _exec(args: dict, ctx: ToolContext) -> str:
    """Run a program file in the background with what to do once it ends (ADR
    0119). The program type comes from the extension; the reply carries the
    `exec_{type}_{pid}` id, the instruction and the kill-it-sooner guidance."""
    program = args.get("program")
    if not isinstance(program, str) or not program.strip():
        raise ToolError("`program` is required: the path of the program file to run "
                        "(.py, .sh/.bash on POSIX, .ps1 on Windows).")
    continue_with = _check_continue(args.get("continue_with"))
    path = os.path.abspath(os.path.join(ctx.cwd, program.strip()))
    ext = os.path.splitext(path)[1].lower()
    ptype = PROGRAM_TYPES.get(ext)
    if ptype is None:
        raise ToolError(
            f"Unknown program type {ext or '(no extension)'}: exec_run_then runs .py, "
            ".sh/.bash and .ps1 files. Write the program to a file with one of those "
            "extensions first, or run a command with the background start tool.")
    if ptype == "bash" and IS_WINDOWS:
        raise ToolError(
            ".sh/.bash programs need bash, which Windows does not offer here; "
            "use a .py program instead.")
    if ptype == "powershell" and not IS_WINDOWS:
        raise ToolError(
            ".ps1 programs need PowerShell, which this platform does not offer; "
            "use a .py or .sh program instead.")
    if ptype == "python":
        argv = [find_python(), path]
        shell = "python"
    elif ptype == "bash":
        argv = [find_bash(), path]
        shell = "bash"
    else:
        exe = find_powershell()
        if not exe:
            raise ToolError("PowerShell was not found on this machine.")
        argv = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path]
        shell = "PowerShell"
    entry = await _register(argv, shell, ctx, path, continue_with,
                            stop_hint=_stop_hint("<pid>"), etype=ptype)
    return (f"{entry.id}\n"
            "It runs on its own now: no polling — when it ends, its result comes back "
            "to you as a message together with this instruction, and you carry it out "
            f"then: {continue_with}\n"
            f"{_stop_hint(entry.proc.pid)} It ends with this session.")


async def _settle(entry: _Entry) -> None:
    """A command that is on its way out is given a moment to be reaped, so a
    query reports its final state rather than a stale "running". A command
    that keeps running costs a fraction of a second."""
    if entry.status != "running" or not (entry.pending or entry.stream_done):
        return
    for _ in range(2):
        entry.new_data.clear()
        if entry.status != "running" or not (entry.pending or entry.stream_done):
            return
        try:
            await asyncio.wait_for(entry.new_data.wait(), 0.3)
        except asyncio.TimeoutError:
            return


async def _output(args: dict, ctx: ToolContext, query: str = "") -> str:
    entry = _entry(args, ctx)
    if entry.id.startswith("exec_"):
        raise ToolError(
            f"{entry.id} was started with exec_run_then, so it is never polled: when it "
            "ends, its result comes back as a message together with its `continue_with` "
            f"instruction. {_stop_hint(entry.proc.pid)}")
    wait_s = resolve_wait_s(args.get("wait_s"), ctx.settings)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    # Wait only when there is nothing new yet: wait for the next chunk or the
    # exit, never past the deadline. The event is cleared before the check, so
    # a chunk arriving in between is not lost.
    while entry.status == "running" and not entry.pending and wait_s > 0:
        entry.new_data.clear()
        if entry.pending:
            break
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        try:
            await asyncio.wait_for(entry.new_data.wait(), remaining)
        except asyncio.TimeoutError:
            break
    await _settle(entry)
    text = entry.take()
    if not text:
        text = "(no new output)" if entry.status == "running" else "(no further output)"
    extra = []
    if entry.out.total > len(entry.out.tail) and entry.out.path:
        extra.append(f"full output: {entry.out.path}")
    extra.append(entry.describe())
    return f"{text}\n\n[{'; '.join(extra)}]"


async def _kill(args: dict, ctx: ToolContext) -> str:
    entry = _entry(args, ctx)
    if entry.id.startswith("exec_"):
        raise ToolError(
            f"{entry.id} was started with exec_run_then: the background tools do not stop "
            f"it. {_stop_hint(entry.proc.pid)}")
    if entry.status == "running":
        await _let_output_land(entry)  # so the kill reports what was actually printed
        entry.status = "killed"
        entry.ended_at = time.time()
        kill_tree(entry.proc)
        try:
            await asyncio.wait_for(entry.proc.wait(), 5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        if entry.pump:
            entry.pump.cancel()
        _changed(entry.session_id)
        taken = entry.take()
        _deliver(entry, taken)  # a run_then shell the model stopped still delivers
        text = taken or "(it printed nothing more)"
        return f"{text}\n\n[killed]"
    # Already over: report what is left and the real end, not a pretend kill.
    text = entry.take() or "(nothing since the last query)"
    return f"{text}\n\n[Already ended: {entry.describe()}.]"


# -- tool definitions ------------------------------------------------------

def _start_params(what: str) -> dict:
    return {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": f"{what} command to run in the background"},
        },
        "required": ["command"],
    }


def _exec_params() -> dict:
    return {
        "type": "object",
        "properties": {
            "program": {
                "type": "string",
                "description": "Path of the program file to run (.py, .sh/.bash on POSIX, .ps1 on "
                               "Windows); relative paths resolve against the working directory.",
            },
            "continue_with": {
                "type": "string",
                "description": "What you will do once the program ends. When it ends, its result code "
                               "and new output come back into this conversation as a message together "
                               "with this text, and you carry it out then — no polling needed. At most "
                               f"{CONTINUE_MAX} characters.",
            },
        },
        "required": ["program", "continue_with"],
    }


def _start_handler(starter, argv_of, shell: str, query: str, stop: str, name: str):
    """The start tool's handler. It takes `command` only: a model that still
    says `notify` is told where the delivery went (ADR 0117), not ignored."""
    async def handler(args: dict, ctx: ToolContext) -> str:
        if "notify" in args:
            raise ToolError(
                f"{name} does not take `notify` any more. To have the result sent back "
                f"together with what to do next, run a program file with the exec_run_then "
                f"tool, which takes `program` and `continue_with`; otherwise start it here "
                f"and poll the {query} tool.")
        return await starter(argv_of(args["command"]), shell, query, stop, ctx, str(args["command"]))
    return handler


def _output_params(settings: dict | None = None) -> dict:
    return {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The id the start tool returned (bg_…)"},
            "wait_s": {"type": "number",
                       "description": "Wait up to this many seconds for new output or the exit. "
                                      + shell_timeout_note(settings)},
        },
        "required": ["id"],
    }


def _kill_params() -> dict:
    return {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The id the start tool returned (bg_…)"},
        },
        "required": ["id"],
    }


def background_tools(settings: dict | None = None, run_then: bool = False) -> list[Tool]:
    """The background trio for this platform's own shell, mirroring
    `shell_tools`: POSIX bash; Windows powershell. One set, never two.
    `run_then` adds the fifth tool of the family (ADR 0119): exec_run_then,
    a program file that carries on when it ends. Without it the tool is not
    offered at all, so a session whose switches keep it away never sees it."""
    tools: list[Tool] = []

    def add(prefix: str, shell: str, what: str, argv_of) -> None:
        start_name, query, stop = f"{prefix}_background", f"{prefix}_output", f"{prefix}_kill"
        tools.append(Tool(
            start_name,
            f"Start a {shell} command in the background and return at once with an id: long "
            f"servers, builds and tests do not hold the turn. Read what it prints with the "
            f"{query} tool, stop it with the {stop} tool. {what}.",
            _start_params(what),
            _start_handler(_run_and_poll, argv_of, shell, query, stop, start_name),
        ))
        tools.append(Tool(
            query,
            f"Report what a background {shell} command printed since the last call (the new "
            f"output only), plus its state: running, exited with its code, or killed. "
            f"`wait_s` makes the call wait that long for new output or the exit first. "
            "(Not for a program started with exec_run_then — it delivers automatically.) "
            + shell_timeout_note(settings),
            _output_params(settings),
            lambda args, ctx, q=query: _output(args, ctx, q),
        ))
        tools.append(Tool(
            stop,
            f"Stop a background {shell} command: the whole process group dies, and what it "
            f"printed last is reported. Its record stays queryable until the session ends.",
            _kill_params(), _kill,
        ))

    if not IS_WINDOWS:
        add("bash", "bash", "It starts in the task working directory, which every relative path and command resolves against",
            lambda cmd: [find_bash(), "-c", cmd])
    else:
        # One background trio per platform, the platform's own shell: on
        # Windows that is powershell, even when WSL would offer a bash —
        # the foreground bash tool covers the WSL case (ADR 0026).
        exe = find_powershell()
        if exe:
            def ps_argv(cmd: str, _exe: str = exe) -> list[str]:
                return [_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PS_PREFIX + cmd]
            add("powershell", "PowerShell", "It starts in the task working directory", ps_argv)
    if run_then:
        tools.append(Tool(
            "exec_run_then",
            "Start a program file (.py, .sh/.bash on POSIX, .ps1 on Windows) in the background "
            "and have its result sent back to you when it ends, together with what you write "
            "in `continue_with`: end the turn and you are woken to carry it out, no polling "
            "needed. It is not queryable or stoppable with the background tools: to stop it "
            "sooner, run `kill <pid>` with the shell tool (the start reply names the pid).",
            _exec_params(), _exec,
        ))
    return tools


# -- for people: the panel and the TUI (ADR 0034) ----------------------------

PEEK_LINES = 200  # lines of output a person is shown


def _info(entry: _Entry) -> dict:
    return {"id": entry.id, "shell": entry.shell, "command": entry.command,
            "status": entry.status, "returncode": entry.returncode,
            "started_at": entry.started_at, "ended_at": entry.ended_at}


def list_session(session_id: str) -> list[dict]:
    """Every background shell the session still has a record of, ended ones
    included."""
    return [_info(e) for e in _registry.get(session_id, {}).values()]


def peek(session_id: str, bg_id: str, lines: int = PEEK_LINES) -> dict | None:
    """One shell with the tail of everything it printed. Read-only: what the
    model has not been told yet stays untold, so its next query loses nothing."""
    entry = _registry.get(session_id, {}).get(bg_id)
    if entry is None:
        return None
    text = bytes(entry.out.tail).decode("utf-8", "replace").replace("\r\n", "\n")
    rows = text.split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    truncated = len(rows) > lines or entry.out.total > len(entry.out.tail)
    return {**_info(entry), "output": "\n".join(rows[-lines:]), "truncated": truncated,
            "total_bytes": entry.out.total, "path": entry.out.path}


async def kill(session_id: str, bg_id: str) -> dict | None:
    """A person stops a shell. The model's unread output is left for its
    next query, which also tells it the shell was killed. A run_then shell
    still delivers: the model did not stop it, so it learns of the end and
    of what was printed through the delivery message (ADR 0117)."""
    entry = _registry.get(session_id, {}).get(bg_id)
    if entry is None:
        return None
    if entry.status == "running":
        await _let_output_land(entry)  # the delivery should carry what was printed
        entry.status = "killed"
        entry.ended_at = time.time()
        kill_tree(entry.proc)
        try:
            await asyncio.wait_for(entry.proc.wait(), 5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        _changed(session_id)
        _deliver(entry)
    return _info(entry)


# -- lifecycle -------------------------------------------------------------

async def _stop_entries(entries: list[_Entry]) -> None:
    for e in entries:
        if e.status == "running":
            e.status = "killed"
            kill_tree(e.proc)
    for e in entries:
        if e.proc.returncode is None:
            try:
                await asyncio.wait_for(e.proc.wait(), 5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        if e.pump:
            e.pump.cancel()
    entries.clear()


async def kill_session(session_id: str) -> None:
    """Terminate every background shell of a session: it was deleted, or its
    single task ended."""
    reg = _registry.pop(session_id, None)
    if reg:
        await _stop_entries(list(reg.values()))


def schedule_kill(session_id: str) -> None:
    """Kill a session's shells soon: a background task when a loop is running,
    a straight kill when not (there is nothing to await without a loop)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        reg = _registry.pop(session_id, None)
        if reg:
            for e in reg.values():
                if e.status == "running":
                    e.status = "killed"
                    kill_tree(e.proc)
                if e.pump:
                    e.pump.cancel()
        return
    asyncio.get_running_loop().create_task(kill_session(session_id))


async def kill_all() -> None:
    """The service is shutting down: nothing survives a restart."""
    for sid in list(_registry):
        await kill_session(sid)


# -- the prompt's {background_funs} ----------------------------------------

def prompt_section(tool_names: list[str]) -> str:
    """The text for `{background_funs}`: what the background tools do. Empty
    when this turn has none, so the variable is removed from the prompt.
    There is at most one trio per platform, so `start` names it. The two
    ways to run something — poll a command, run a program to completion —
    are laid out only when exec_run_then is offered; without it the section
    describes the poll path alone (ADR 0119)."""
    trios = [n for n in ("bash_background", "powershell_background") if n in tool_names]
    if not trios:
        return ""
    start = trios[0]
    prefix = start[:-len("_background")]
    query, stop = f"{prefix}_output", f"{prefix}_kill"
    offered = "exec_run_then" in tool_names
    head = ("You also have background shell tools: a long command does not have to hold "
            "the turn, in one of two ways."
            if offered else
            "You also have background shell tools: a long command does not have to hold the turn.")
    poll_bullet = (f"- Poll it: " if offered else "- ") + (
        f"the start tool ({start}) runs a command in the background and returns an id "
        f"(bg_…) at once. Use it for servers, builds, long tests — anything that would run "
        f"past the command timeout. The query tool ({query}) reports the output since your "
        f"last call, plus the state: running, exited with its code, or killed. `wait_s` "
        f"makes it wait that long first; with no `wait_s` it takes what is there at once. "
        f"The stop tool ({stop}) kills the whole process group and reports what it printed "
        f"last.")
    exec_bullet = (
        "\n- Run a program to completion (exec_run_then): give it a program file (.py, "
        ".sh/.bash on POSIX, .ps1 on Windows) and `continue_with` — what you will do once "
        "it ends; write the program to a file first when it does not exist. When the program "
        "ends, its result code and new output come back into this conversation as a message "
        "together with that text — end the turn and you will be woken to carry it out, no "
        "polling. A program started this way is not queryable with the background tools and "
        "they do not stop it either: to stop it sooner, run `kill <pid>` with the shell tool "
        "(the start reply names the pid). A delivery only happens while this session is "
        "alive: in a task, a program still running when the task ends is stopped and "
        "delivers nothing."
        if offered else "")
    return f"""\
<background_shells>
{head}

{poll_bullet}{exec_bullet}

A background shell lives as long as this conversation does: for a task, until the task ends. \
At most {MAX_PER_SESSION} run at once. A non-zero exit code is reported, not an error — judge it yourself.
</background_shells>"""
