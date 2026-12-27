"""Windows child processes without a console window (ADR 0137).

On Linux the Windows-only flag constants do not exist, so the tests put the
real values on `subprocess` (like desktop/tests/test_desktop.py does), flip
each module's own `IS_WINDOWS` and capture what the fake launcher receives.
The non-Windows branch must keep exactly the arguments it had before.
"""

from __future__ import annotations

import asyncio
import subprocess
import types

import pytest

from mrouteagent import changes, computer_backends, skills, winproc
from mrouteagent.tools import ToolContext
from mrouteagent.tools import bgshell, shell

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008

GROUP = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
NO_GROUP = CREATE_NO_WINDOW


@pytest.fixture(autouse=True)
def windows_constants(monkeypatch):
    """The real Windows values on the `subprocess` module (absent on Linux)."""
    for name, value in (("CREATE_NO_WINDOW", CREATE_NO_WINDOW),
                        ("CREATE_NEW_PROCESS_GROUP", CREATE_NEW_PROCESS_GROUP),
                        ("DETACHED_PROCESS", DETACHED_PROCESS)):
        monkeypatch.setattr(subprocess, name, value, raising=False)


def assert_hidden(flags: int, *, group: bool) -> None:
    assert flags == (GROUP if group else NO_GROUP)
    assert flags & CREATE_NO_WINDOW
    assert not flags & DETACHED_PROCESS  # ADR 0065: it would cancel the hidden console
    assert bool(flags & CREATE_NEW_PROCESS_GROUP) is group


# -- the pure function --------------------------------------------------------

def test_hidden_creationflags_is_no_window_plus_an_optional_process_group():
    assert winproc.hidden_creationflags() == NO_GROUP
    assert winproc.hidden_creationflags(group=True) == GROUP
    assert_hidden(winproc.hidden_creationflags(group=False), group=False)
    assert_hidden(winproc.hidden_creationflags(group=True), group=True)


def test_hidden_creationflags_is_zero_where_the_constants_do_not_exist(monkeypatch):
    import importlib

    for name in ("CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"):
        monkeypatch.delattr(subprocess, name, raising=False)
    importlib.reload(winproc)  # uses getattr on `subprocess` at call time, not import time
    try:
        assert winproc.hidden_creationflags() == 0
        assert winproc.hidden_creationflags(group=True) == 0
    finally:
        importlib.reload(winproc)


# -- fakes --------------------------------------------------------------------

class FakeReader:
    def __init__(self):
        self.chunks = []

    async def read(self, n: int) -> bytes:
        if self.chunks:
            return self.chunks.pop(0)
        return b""


class FakeProc:
    def __init__(self, *, out: bytes = b"", err: bytes = b"", returncode: int = 0):
        self.pid = 4242
        self.returncode = returncode
        self.stdout = FakeReader()
        if out:
            self.stdout.chunks.append(out)
        self.stderr = FakeReader()
        if err:
            self.stderr.chunks.append(err)

    async def wait(self) -> int:
        return self.returncode

    async def communicate(self, stdin=None):
        out = await self.stdout.read(65536)
        err = await self.stderr.read(65536)
        if isinstance(stdin, int):
            stdin = None
        return out, err

    def kill(self) -> None:
        pass


async def fake_exec(proc: FakeProc, calls: list):
    async def run(*argv, **kwargs):
        calls.append((list(argv), dict(kwargs)))
        return proc

    return run


class FakeRun:
    """Captures `subprocess.run(argv, **kwargs)` and answers with a canned result."""

    def __init__(self, returncode: int = 0, stdout: bytes | str = b"", stderr: bytes | str = b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[tuple[list, dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        return types.SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


# -- tools/shell.py -----------------------------------------------------------

async def test_run_hides_the_console_and_keeps_the_process_group_on_windows(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(shell, "IS_WINDOWS", True)
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", await fake_exec(FakeProc(out=b"hi\n"), calls))
    assert await shell._run(["powershell", "-Command", "Write-Output hi"], str(tmp_path), 10) == "hi"
    assert len(calls) == 1
    kwargs = calls[0][1]
    assert_hidden(kwargs["creationflags"], group=True)
    assert "start_new_session" not in kwargs


async def test_run_keeps_its_posix_arguments(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(shell, "IS_WINDOWS", False)
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", await fake_exec(FakeProc(out=b"hi\n"), calls))
    await shell._run(["bash", "-c", "echo hi"], str(tmp_path), 10)
    kwargs = calls[0][1]
    assert kwargs.get("start_new_session") is True
    assert "creationflags" not in kwargs


async def test_version_probe_is_hidden_on_windows_only(monkeypatch):
    calls: list = []
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec",
                        await fake_exec(FakeProc(out=b"git version 2.40.1"), calls))
    monkeypatch.setattr(shell, "IS_WINDOWS", True)
    assert await shell._version_of("git") == "2.40.1"
    assert_hidden(calls[0][1]["creationflags"], group=False)

    calls.clear()
    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec",
                        await fake_exec(FakeProc(out=b"git version 2.40.1"), calls))
    monkeypatch.setattr(shell, "IS_WINDOWS", False)
    assert await shell._version_of("git") == "2.40.1"
    assert "creationflags" not in calls[0][1]


def test_wsl_probe_is_hidden_on_windows(monkeypatch):
    run = FakeRun(returncode=1, stdout=b"")
    monkeypatch.setattr(shell, "IS_WINDOWS", True)
    monkeypatch.setattr(shell, "_wsl_available_cache", None)
    monkeypatch.setattr(shell.shutil, "which", lambda name: "C:/Windows/System32/wsl.exe")
    monkeypatch.setattr(shell.subprocess, "run", run)
    assert shell.wsl_available() is False
    assert run.calls and run.calls[0][0] == ["wsl.exe", "-l", "-q"]
    assert_hidden(run.calls[0][1]["creationflags"], group=False)


def test_wsl_probe_is_not_run_at_all_off_windows(monkeypatch):
    run = FakeRun(returncode=0)
    monkeypatch.setattr(shell, "IS_WINDOWS", False)
    monkeypatch.setattr(shell, "_wsl_available_cache", None)
    monkeypatch.setattr(shell.shutil, "which", lambda name: "C:/Windows/System32/wsl.exe")
    monkeypatch.setattr(shell.subprocess, "run", run)
    assert shell.wsl_available() is False
    assert run.calls == []


def test_kill_tree_runs_taskkill_hidden_on_windows(monkeypatch):
    run = FakeRun(returncode=0)
    monkeypatch.setattr(shell, "IS_WINDOWS", True)
    monkeypatch.setattr(shell.subprocess, "run", run)
    proc = FakeProc()
    proc.returncode = None
    shell.kill_tree(proc)
    assert run.calls and run.calls[0][0][:4] == ["taskkill", "/F", "/T", "/PID"]
    assert_hidden(run.calls[0][1]["creationflags"], group=False)


# -- tools/bgshell.py ---------------------------------------------------------

async def test_register_hides_the_console_for_background_and_exec_on_windows(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(bgshell, "IS_WINDOWS", True)
    monkeypatch.setattr(bgshell.asyncio, "create_subprocess_exec", await fake_exec(FakeProc(), calls))
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": "s_winproc"})
    try:
        entry = await bgshell._register(["powershell", "-Command", "x"], "PowerShell", ctx, "x", "use kill")
        assert len(calls) == 1
        kwargs = calls[0][1]
        assert_hidden(kwargs["creationflags"], group=True)
        assert "start_new_session" not in kwargs
        if entry.pump is not None:
            await asyncio.gather(entry.pump, return_exceptions=True)
    finally:
        await bgshell.kill_all()
        bgshell.reset()


async def test_register_keeps_its_posix_arguments(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(bgshell, "IS_WINDOWS", False)
    monkeypatch.setattr(bgshell.asyncio, "create_subprocess_exec", await fake_exec(FakeProc(), calls))
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": "s_winproc"})
    try:
        entry = await bgshell._register(["bash", "-c", "x"], "bash", ctx, "x", "use kill")
        kwargs = calls[0][1]
        assert kwargs.get("start_new_session") is True
        assert "creationflags" not in kwargs
        if entry.pump is not None:
            await asyncio.gather(entry.pump, return_exceptions=True)
    finally:
        await bgshell.kill_all()
        bgshell.reset()


# -- computer_backends.py -----------------------------------------------------

def _spec(tmp_path) -> computer_backends.BackendSpec:
    return computer_backends.BackendSpec(
        backend="dsh", cwd=str(tmp_path), inputs_dir=str(tmp_path / "in"),
        outputs_dir=str(tmp_path / "out"), instruction="hi", task_id="rcpt_winproc")


async def test_execute_hides_the_console_and_drops_start_new_session_on_windows(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(computer_backends, "IS_WINDOWS", True)
    monkeypatch.setattr(computer_backends.asyncio, "create_subprocess_exec",
                        await fake_exec(FakeProc(out=b"", err=b""), calls))
    result = await computer_backends._execute(_spec(tmp_path), {}, ["dsh", "-x"], "prompt")
    assert len(calls) == 1
    kwargs = calls[0][1]
    assert_hidden(kwargs["creationflags"], group=False)
    assert "start_new_session" not in kwargs
    assert result.ok is False  # nothing usable in the empty output, but the launch arguments are what is asserted here


async def test_execute_keeps_start_new_session_off_windows(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(computer_backends, "IS_WINDOWS", False)
    monkeypatch.setattr(computer_backends.asyncio, "create_subprocess_exec",
                        await fake_exec(FakeProc(), calls))
    await computer_backends._execute(_spec(tmp_path), {}, ["dsh", "-x"], "prompt")
    kwargs = calls[0][1]
    assert kwargs.get("start_new_session") is True
    assert "creationflags" not in kwargs


async def test_capture_hides_the_console_on_windows_only(monkeypatch, tmp_path):
    calls: list = []
    proc = FakeProc(out=b"models\n")
    monkeypatch.setattr(computer_backends.asyncio, "create_subprocess_exec", await fake_exec(proc, calls))
    monkeypatch.setattr(computer_backends, "IS_WINDOWS", True)
    assert await computer_backends._capture(["dsh", "list"], {}) == "models\n"
    assert_hidden(calls[0][1]["creationflags"], group=False)
    assert "start_new_session" not in calls[0][1]

    calls.clear()
    proc2 = FakeProc(out=b"models\n")
    monkeypatch.setattr(computer_backends.asyncio, "create_subprocess_exec", await fake_exec(proc2, calls))
    monkeypatch.setattr(computer_backends, "IS_WINDOWS", False)
    assert await computer_backends._capture(["dsh", "list"], {}) == "models\n"
    assert calls[0][1].get("start_new_session") is True
    assert "creationflags" not in calls[0][1]


def test_opencode_executable_probe_is_hidden_on_windows(monkeypatch, tmp_path):
    home = tmp_path / "home"
    bindir = home / ".opencode" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "opencode"
    exe.write_text("", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(computer_backends.shutil, "which", lambda name: None)
    run = FakeRun(returncode=0, stdout=b"1.0.0")
    monkeypatch.setattr(computer_backends.subprocess, "run", run)

    monkeypatch.setattr(computer_backends, "IS_WINDOWS", True)
    assert computer_backends._opencode_executable() == str(exe)
    assert_hidden(run.calls[0][1]["creationflags"], group=False)

    run.calls.clear()
    monkeypatch.setattr(computer_backends, "IS_WINDOWS", False)
    assert computer_backends._opencode_executable() == str(exe)
    assert "creationflags" not in run.calls[0][1]


# -- changes.py and skills.py -------------------------------------------------

def test_git_in_changes_is_hidden_on_windows_only(monkeypatch):
    run = FakeRun(returncode=0, stdout=b"")
    monkeypatch.setattr(changes.subprocess, "run", run)
    monkeypatch.setattr(changes, "IS_WINDOWS", True)
    changes._git("/repo", "status")
    assert_hidden(run.calls[0][1]["creationflags"], group=False)

    run.calls.clear()
    monkeypatch.setattr(changes, "IS_WINDOWS", False)
    changes._git("/repo", "status")
    assert "creationflags" not in run.calls[0][1]


def test_skill_git_clone_is_hidden_on_windows_only(monkeypatch, tmp_path):
    monkeypatch.setattr(skills, "system_skills_dir", lambda: tmp_path / "skills")
    run = FakeRun(returncode=1, stderr="boom")
    monkeypatch.setattr(subprocess, "run", run)  # the function imports `subprocess` locally

    monkeypatch.setattr(skills.sys, "platform", "win32")
    with pytest.raises(ValueError, match="boom"):
        skills.install_system_skill("git", "https://example.invalid/skills.git")
    assert run.calls[0][0][:2] == ["git", "clone"]
    assert_hidden(run.calls[0][1]["creationflags"], group=False)

    run.calls.clear()
    monkeypatch.setattr(skills.sys, "platform", "linux")
    with pytest.raises(ValueError, match="boom"):
        skills.install_system_skill("git", "https://example.invalid/skills.git")
    assert "creationflags" not in run.calls[0][1]
