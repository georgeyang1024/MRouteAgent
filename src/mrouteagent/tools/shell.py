"""Command execution tools.

Linux and macOS get `bash`. Windows gets `powershell`, plus a `bash` that runs
inside WSL when a WSL distribution is installed. Every call spawns a fresh
process in the task working directory, so `cd` does not carry over.
"""

from __future__ import annotations

import asyncio
import math
import ntpath
import os
import platform
import secrets
import shutil
import signal
import subprocess
from pathlib import Path
import re
import sys
import tempfile

from ..defaults import DEFAULT_SETTINGS
from ..winproc import hidden_creationflags
from .base import Tool, ToolContext, ToolError

MAX_LINES = 2000
MAX_BYTES = 50 * 1024
IS_WINDOWS = sys.platform == "win32"

_PS_PREFIX = (
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "$OutputEncoding = [Console]::OutputEncoding; "
)


def find_bash() -> str:
    for candidate in ("/bin/bash", shutil.which("bash"), shutil.which("sh")):
        if candidate and os.path.exists(candidate):
            return candidate
    return "sh"


def find_powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


_wsl_available_cache: bool | None = None


def wsl_available() -> bool:
    """True when wsl.exe exists and at least one distribution is installed."""
    global _wsl_available_cache
    if _wsl_available_cache is not None:
        return _wsl_available_cache
    if not IS_WINDOWS or not shutil.which("wsl.exe"):
        _wsl_available_cache = False
        return False
    try:
        out = subprocess.run(
            ["wsl.exe", "-l", "-q"], capture_output=True, timeout=15, stdin=subprocess.DEVNULL,
            **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {}),
        )
    except (OSError, subprocess.SubprocessError):
        _wsl_available_cache = False
        return False
    if out.returncode != 0:
        _wsl_available_cache = False
        return False
    names = out.stdout.decode("utf-16-le", "ignore").replace("\x00", "").strip()
    _wsl_available_cache = bool(names)
    return _wsl_available_cache


def kill_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=15, stdin=subprocess.DEVNULL,
                creationflags=hidden_creationflags(),
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


class _Output:
    """Keeps the tail of the output in memory; once it outgrows the limit the
    full output is also written to a temp file."""

    KEEP = MAX_BYTES * 4

    def __init__(self) -> None:
        self.tail = bytearray()
        self.total = 0
        self.path: str | None = None
        self._file = None

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if self._file is None and self.total > MAX_BYTES:
            self.path = os.path.join(tempfile.gettempdir(), f"mrouteagent-shell-{secrets.token_hex(8)}.log")
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self._file = os.fdopen(fd, "wb")
            self._file.write(self.tail)
        if self._file is not None:
            self._file.write(chunk)
        self.tail += chunk
        if len(self.tail) > self.KEEP:
            del self.tail[: len(self.tail) - self.KEEP]

    def close(self) -> None:
        if self._file is not None:
            self._file.close()

    def render(self) -> str:
        body, truncated, shown = tail_text(self.tail, self.total)
        if truncated:
            where = f" Full output: {self.path}" if self.path else ""
            body += f"\n\n[Output truncated: showing the last {shown} lines.{where}]"
        return body


def tail_text(data: bytes, total: int) -> tuple[str, bool, int]:
    """The readable tail of a command's output: the last MAX_LINES lines or
    MAX_BYTES bytes, decoded, CRLF flattened to LF. `total` is the full size
    of the stream, so a cut-off head is detected. Returns (text, truncated,
    how many lines the tail shows)."""
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    dropped_head = total > len(data)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if dropped_head and lines:
        lines.pop(0)  # first kept line is probably cut in the middle
    kept: list[str] = []
    size = 0
    for line in reversed(lines):
        n = len(line.encode("utf-8")) + 1
        if kept and (len(kept) >= MAX_LINES or size + n > MAX_BYTES):
            break
        if not kept and n > MAX_BYTES:
            line = line.encode("utf-8")[-MAX_BYTES:].decode("utf-8", "ignore")
            n = MAX_BYTES
        kept.append(line)
        size += n
    kept.reverse()
    return "\n".join(kept), dropped_head or len(kept) < len(lines), len(kept)


TURN_ENV_KEYS = ("MROUTEAGENT_SESSION_ID", "MROUTEAGENT_TASK_ID", "MROUTEAGENT_AGENT",
                 "MROUTEAGENT_MODEL", "MROUTEAGENT_SLOT", "MROUTEAGENT_DATA_DIR",
                 "MROUTEAGENT_SHARED_DIR")


def child_env(ctx) -> dict[str, str]:
    """The MROUTEAGENT_* turn variables for shell subprocesses (spec §4.4/§6).
    A parent process's same-named turn variables are dropped first: the turn's
    value wins, including an empty string, and a turn without a shared dir
    (a delegated subtask) does not inherit one from the service's own env."""
    env = dict(os.environ)
    path = shutil.which("mrouteagent")
    if not path:
        pkg = Path(__file__).resolve().parents[1]
        parent = str(pkg.parent)
        if parent not in env.get("PATH", "").split(os.pathsep):
            env["PATH"] = env.get("PATH", "") + os.pathsep + parent
    for key in TURN_ENV_KEYS:
        env.pop(key, None)
    for key, value in (getattr(ctx, "env", None) or {}).items():
        if key.startswith("MROUTEAGENT_"):
            env[key] = str(value)
    return env


async def _run(argv: list[str], cwd: str, timeout: float | None,
               by_default: bool = False, ctx=None) -> str:
    if not os.path.isdir(cwd):
        raise ToolError(f"Working directory does not exist: {cwd}")
    kwargs: dict = {"env": child_env(ctx) if ctx is not None else None}
    if IS_WINDOWS:
        # ADR 0137: a hidden console, and the process group kill_tree targets.
        kwargs["creationflags"] = hidden_creationflags(group=True)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kwargs,
        )
    except OSError as e:
        raise ToolError(f"Could not start {argv[0]}: {e}") from e

    out = _Output()

    async def pump() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            out.feed(chunk)
        await proc.wait()

    timed_out = False
    try:
        await asyncio.wait_for(pump(), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        kill_tree(proc)
    except asyncio.CancelledError:
        kill_tree(proc)
        raise
    finally:
        out.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass

    text = out.render() or "(no output)"
    if timed_out:
        hint = (" (the default limit; pass `timeout` for a command that really needs longer, "
                "or narrow the command down)") if by_default else ""
        raise ToolError(f"{text}\n\nCommand timed out after {timeout:g} seconds{hint}")
    if proc.returncode:
        raise ToolError(f"{text}\n\nCommand exited with code {proc.returncode}")
    return text


# The command timeout lives in the settings (defaults.py): the default stop
# time for a command without a `timeout` of its own, and the upper bound an
# LLM-requested `timeout` may reach. The tool reads the same values, so there
# is one place to change them.
DEFAULT_TIMEOUT_S = float(DEFAULT_SETTINGS["command_timeout_s"])
_DEFAULT_MAX_TIMEOUT_S = float(DEFAULT_SETTINGS["command_timeout_max_s"])
_MAX_TIMEOUT_KEYS = (
    "command_timeout_max_s", "max_command_timeout_s", "command_timeout_maximum_s",
    "max_command_timeout", "command_timeout_limit_s", "command_timeout_cap_s",
)


def _number(val) -> float | None:
    """`val` as a finite number, or None when it is not one: missing, a bool,
    unparseable text, nan or inf. A bool is not a timeout — JSON `false` must
    not silently become "no limit", nor `true` become one second."""
    if isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _max_timeout(settings: dict | None) -> float | None:
    """Upper bound an LLM-requested command timeout may reach, from the
    service's settings. An explicit 0 (or less) means no cap; a missing or
    invalid value falls back to the task limit and then the built-in default
    (defaults.py), so a cap is always in place unless it was switched off."""
    settings = settings or {}
    for key in _MAX_TIMEOUT_KEYS:
        v = _number(settings.get(key))
        if v is not None:
            return v if v > 0 else None
    # Fall back to any setting whose name advertises a command-timeout cap.
    for key, val in settings.items():
        if val is None:
            continue
        lk = str(key).lower()
        if ("command" in lk and "timeout" in lk
                and any(w in lk for w in ("max", "limit", "cap", "maximum"))):
            v = _number(val)
            if v is not None:
                return v if v > 0 else None
    # A command can never outlive the task that runs it.
    v = _number(settings.get("task_timeout_s"))
    if v is not None and v > 0:
        return v
    # Still nothing configured: the built-in default cap.
    return _DEFAULT_MAX_TIMEOUT_S if _DEFAULT_MAX_TIMEOUT_S > 0 else None


def _default_timeout(settings: dict | None) -> float:
    """The stop time for a command without a `timeout` of its own; 0 = no
    limit. A missing, invalid or non-finite setting falls back to the built-in
    default instead of crashing the call."""
    settings = settings or {}
    v = _number(settings.get("command_timeout_s"))
    return v if v is not None else DEFAULT_TIMEOUT_S


def resolve_wait_s(value, settings: dict | None) -> float:
    """Seconds a status/query tool waits: 0 when omitted, else the requested
    positive number capped by the system's `command_timeout_max_s`.

    An explicit 0 is a bad argument (the way to take the current state is to
    omit the field). The cap setting cannot be 0 in normal service settings
    (API and panel enforce a minimum of 1); if a turn carries a broken value,
    fall back to the built-in default cap rather than waiting forever.
    """
    if value is None:
        return 0.0
    seconds = _number(value)
    if seconds is None or seconds <= 0:
        raise ToolError("`wait_s` must be a positive number of seconds; omit it to "
                        "take the current state without waiting.")
    cap = _max_timeout(settings)
    return min(seconds, cap if cap is not None and cap > 0 else _DEFAULT_MAX_TIMEOUT_S)


def resolve_wait_timeout(value, settings: dict | None = None) -> float:
    """Seconds a `wait` call waits: the configured command default when the
    field is omitted, else a positive number capped like a command's timeout.
    `resolve_wait_s` is the variant for status tools, where omitting means
    taking the current state at once instead of waiting."""
    if value is None:
        default = _default_timeout(settings)
        return default if default > 0 else DEFAULT_TIMEOUT_S
    seconds = _number(value)
    if seconds is None or seconds <= 0:
        raise ToolError("`timeout_s` must be a positive number of seconds.")
    cap = _max_timeout(settings)
    return min(seconds, cap if cap is not None and cap > 0 else _DEFAULT_MAX_TIMEOUT_S)


def resolve_call_limit_s(settings: dict | None) -> float:
    """The total time an operation that takes no duration from its caller may
    run, from the same two settings: the default command timeout (a broken 0
    or less falls back to the built-in default, as in `resolve_wait_timeout`),
    capped by the max command timeout so it never outlives what the settings
    allow one command to run."""
    limit = _default_timeout(settings)
    if limit <= 0:
        limit = DEFAULT_TIMEOUT_S
    cap = _max_timeout(settings)
    if cap is not None:
        limit = min(limit, cap)
    return limit


def wait_timeout_note(settings: dict | None = None) -> str:
    """The factual default and cap for a wait tool's `timeout_s`."""
    default = _default_timeout(settings)
    default = default if default > 0 else DEFAULT_TIMEOUT_S
    cap = _max_timeout(settings)
    cap = cap if cap is not None and cap > 0 else _DEFAULT_MAX_TIMEOUT_S
    return (f"omit it to use the {default:g}s default; pass a positive "
            f"number of seconds to wait, max {cap:g}s")


def shell_timeout_note(settings: dict | None = None) -> str:
    """The wait rule as applied to this turn's settings, for tool schemas."""
    cap = _max_timeout(settings)
    cap = cap if cap is not None and cap > 0 else _DEFAULT_MAX_TIMEOUT_S
    return (f"omit it to take the current state without waiting; pass a positive "
            f"number of seconds to wait, max {cap:g}s")


def _timeout(args: dict, ctx: ToolContext) -> tuple[float | None, bool]:
    """(seconds, whether that is the default): the call's own `timeout`, else
    the service's default for commands; a default of 0 means no limit. An
    LLM-requested timeout is always capped by the system's configured maximum
    (a missing cap setting falls back to the built-in one). A command without
    a limit can hold a turn until the task's own time is up."""
    t = args.get("timeout", None)
    if t is not None:
        value = _number(t)
        if value is None:
            raise ToolError("`timeout` must be a number of seconds.")
        if value <= 0:
            raise ToolError("`timeout` must be greater than 0 seconds.")
        cap = _max_timeout(ctx.settings)
        if cap is not None:
            value = min(value, cap)
        return value, False
    default = _default_timeout(ctx.settings)
    cap = _max_timeout(ctx.settings)
    if cap is not None and default > 0:
        default = min(default, cap)
    return (default, True) if default > 0 else (None, False)


async def bash(args: dict, ctx: ToolContext) -> str:
    return await _run([find_bash(), "-c", args["command"]], ctx.cwd, *_timeout(args, ctx), ctx=ctx)


async def wsl_bash(args: dict, ctx: ToolContext) -> str:
    return await _run(
        ["wsl.exe", "--cd", ctx.cwd, "--", "bash", "-c", args["command"]], ctx.cwd, *_timeout(args, ctx), ctx=ctx
    )


async def powershell(args: dict, ctx: ToolContext) -> str:
    exe = find_powershell()
    if not exe:
        raise ToolError("PowerShell was not found on this machine.")
    return await _run(
        [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PS_PREFIX + args["command"]],
        ctx.cwd, *_timeout(args, ctx), ctx=ctx,
    )


def _tail(settings: dict | None = None) -> str:
    default = _default_timeout(settings)
    cap = _max_timeout(settings)
    default_text = (f"{default:g}" if default > 0 else "none")
    cap_text = (f"{cap:g}" if cap is not None else "none")
    return (
        " Returns stdout and stderr, truncated to the last 2000 lines or 50KB (the full output is then "
        "saved to a temp file). Each call starts a fresh shell. Stopped after "
        f"{default_text} seconds unless `timeout` is given; `timeout` may not exceed {cap_text}."
    )


def _params(what: str, settings: dict | None = None) -> dict:
    default = _default_timeout(settings)
    cap = _max_timeout(settings)
    default_text = f"{default:g}" if default > 0 else "none"
    cap_text = f"{cap:g}" if cap is not None else "none"
    return {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": f"{what} command to execute"},
            "timeout": {"type": "number", "description": f"Timeout in seconds (default {default_text}, max {cap_text})"},
        },
        "required": ["command"],
    }


def shell_tools(settings: dict | None = None) -> list[Tool]:
    settings = settings or {}
    if not IS_WINDOWS:
        return [Tool("bash", "Execute a bash command. It starts in the session's working directory "
                     "(the `Working directory` in <environment>); relative paths resolve against "
                     "it, and each call is a fresh shell, so `cd` does not carry over." + _tail(settings), _params("Bash", settings), bash)]
    tools = [
        Tool(
            "powershell",
            "Execute a PowerShell command on Windows. It starts in the session's working directory "
        "(the `Working directory` in <environment>); relative paths resolve against it, and each "
        "call is a fresh shell." + _tail(settings),
            _params("PowerShell", settings), powershell,
        )
    ]
    if wsl_available():
        tools.append(
            Tool(
                "bash",
                "Execute a bash command inside WSL (Linux). It starts in the session's working "
                "directory (the `Working directory` in <environment>); relative paths resolve "
                "against it, and each call is a fresh shell. Windows drives are under "
                "/mnt/<drive>." + _tail(settings),
                _params("Bash", settings), wsl_bash,
            )
        )
    return tools


def wsl_path(path: str) -> str:
    """C:\\Users\\me -> /mnt/c/Users/me, the way WSL mounts Windows drives."""
    drive, rest = ntpath.splitdrive(path)  # ntpath: correct whatever platform this runs on
    if len(drive) == 2 and drive[1] == ":":
        return f"/mnt/{drive[0].lower()}{rest.replace(chr(92), '/')}"
    return path.replace(chr(92), "/")


def running_in_wsl() -> bool:
    return not IS_WINDOWS and "microsoft" in platform.release().lower()


def local_cwd(path: str) -> str:
    """The working directory as this process sees it. A service running inside
    WSL is called by agents on the Windows side, which naturally send Windows
    paths (D:\\work\\proj); those are mapped to where WSL mounts the drive."""
    if running_in_wsl() and len(path) >= 3 and path[1] == ":" and path[2] in "\\/" and path[0].isalpha():
        return wsl_path(path)
    return path


def shell_notes(cwd: str, tool_names: list[str], versions: dict[str, str] | None = None) -> str:
    """What the model needs to know about the shells it has: which one is the
    machine's own, and how paths map when one of them runs inside WSL; plus the
    program versions probed at server start, one short line for them."""
    if "powershell" in tool_names and "bash" in tool_names:
        shell = (
            "Shell: powershell runs natively on Windows; bash runs inside WSL, a separate Linux "
            f"environment (working directory {wsl_path(cwd)} there, Windows drives mounted under "
            f"/mnt/<drive>, Windows programs unavailable). The working directory for powershell "
            f"and the file tools is {cwd}, and the file tools take Windows paths."
        )
    elif "powershell" in tool_names:
        shell = "Shell: powershell, running natively on Windows. There is no bash; use PowerShell syntax."
    elif running_in_wsl():
        shell = (
            "Shell: bash inside WSL (Linux) on a Windows machine; Windows drives are under "
            "/mnt/<drive> (D:\\ → /mnt/d). Windows .exe programs work via interop but see a UNC cwd."
        )
    else:
        shell = "Shell: bash, starting in the working directory above; each call is a fresh shell, so `cd` does not carry over."
    if not versions:
        return shell
    listed = ", ".join(f"{name} {ver}" for name, ver in versions.items())
    return f"{shell}\nRuntime versions: {listed}."


# -- program versions for the prompt ---------------------------------------

# The probe list comes from the probe_programs setting (DEFAULT_SETTINGS in
# defaults.py): commands probed once at server start, so the prompt can list
# their versions instead of the model having to run --version itself. A program
# that is missing or fails is left out.
_last_probe: dict[str, str] = {}


def parse_probe_programs(value: str | None) -> list[str]:
    """The probe list from the setting: comma- or whitespace-separated command
    names, in order, without duplicates."""
    seen: list[str] = []
    for word in (value or "").replace(",", " ").split():
        if word not in seen:
            seen.append(word)
    return seen


_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")


async def _version_of(program: str) -> str | None:
    """The program's bare version number, pulled with a regex out of its
    --version output, or None when it is missing, fails, prints no dotted
    number or does not answer within a few seconds. ssh has no --version and
    prints its version on stderr."""
    argv = [program, "-V" if program == "ssh" else "--version"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {}),
        )
    except OSError:
        return None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=5)
    except asyncio.TimeoutError:
        proc.kill()
        return None
    if proc.returncode != 0:
        return None
    text = (out or err).decode("utf-8", "replace")
    m = _VERSION_RE.search(text)
    return m.group(0) if m else None


async def probe_versions(programs: list[str]) -> dict[str, str]:
    """Run each command's version flag once, concurrently, and keep the bare
    version numbers found. An empty list clears the prompt's Runtime line."""
    pairs = await asyncio.gather(*(_version_of(p) for p in programs))
    global _last_probe
    _last_probe = {p: v for p, v in zip(programs, pairs) if v}
    return _last_probe


def cached_versions() -> dict[str, str]:
    """The last probe's result, for the prompt; empty until the server probed."""
    return dict(_last_probe)
