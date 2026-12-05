"""The web terminal (ADR 0062): one interactive shell for the whole service,
shared by every access token ticked for the terminal.

The shell lives on the service, not on a browser tab: viewers come and go
over a WebSocket, a newcomer first gets the recent output replayed, and the
shell ends only when someone stops it, it exits by itself, or the service
stops. Linux and macOS run it on a pseudo-terminal from the standard `pty`
module; Windows on ConPTY through pywinpty."""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import shutil
import signal
import struct
import threading
import warnings
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .tools.shell import IS_WINDOWS, find_powershell, wsl_available

log = logging.getLogger(__name__)

BACKLOG_CHARS = 256 * 1024  # output replayed to a viewer that connects
VIEWER_BACKLOG_CHARS = 1024 * 1024  # output one slow viewer may fall behind by before the oldest is dropped
MAX_INPUT_CHARS = 64 * 1024  # one input message
AUTH_TIMEOUT_S = 5
KILL_GRACE_S = 2

# WebSocket close codes the panel tells apart (4000-4999 are free for applications).
CLOSE_BAD_REQUEST = 4400
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403


@dataclass(frozen=True)
class Shell:
    id: str
    label: str
    argv: tuple[str, ...]


def available_shells() -> list[Shell]:
    """The shells this machine has, the default first."""
    if IS_WINDOWS:
        found: list[Shell] = []
        ps = find_powershell()
        if ps:
            label = "PowerShell 7" if os.path.basename(ps).lower().startswith("pwsh") else "Windows PowerShell"
            found.append(Shell("powershell", label, (ps, "-NoLogo")))
        cmd = os.environ.get("COMSPEC") or shutil.which("cmd")
        if cmd:
            found.append(Shell("cmd", "cmd", (cmd,)))
        if wsl_available():
            found.append(Shell("wsl", "WSL", (shutil.which("wsl.exe") or "wsl.exe", "--cd", "~")))
        return found
    found, seen_paths, seen_ids = [], set(), set()
    for path in (os.environ.get("SHELL"), shutil.which("bash"), shutil.which("sh")):
        if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
            continue
        real, name = os.path.realpath(path), os.path.basename(path)
        if real in seen_paths or name in seen_ids:
            continue
        seen_paths.add(real)
        seen_ids.add(name)
        found.append(Shell(name, name, (path,)))
    return found


def shell_env() -> dict[str, str]:
    env = dict(os.environ)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    return env


class _PosixPty:
    """A child on a pseudo-terminal, read through the event loop."""

    def __init__(self, argv, cwd, cols, rows, on_data, on_exit):
        self.argv, self.cwd, self.on_data, self.on_exit = list(argv), cwd, on_data, on_exit
        self.size = (cols, rows)
        self.pid = 0
        self.fd = -1
        self._pending = b""
        self._writing = False
        self._reading = False
        self._reaped = False
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._loop: asyncio.AbstractEventLoop | None = None
        self.exited = asyncio.Event()

    def start(self) -> None:
        import pty

        env = shell_env()
        # The child execs right away; forkpty in a threaded process is what
        # every pty library does, the warning is about code run before exec.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:  # the child: never return into the service's code
            try:
                os.chdir(self.cwd)
            except OSError:
                pass
            try:
                os.execvpe(self.argv[0], self.argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.resize(*self.size)
        os.set_blocking(fd, False)
        self._loop = asyncio.get_running_loop()
        self._loop.add_reader(fd, self._readable)
        self._reading = True

    def _readable(self) -> None:
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:  # EIO: every process on the terminal has closed it
            data = b""
        if data:
            text = self._decoder.decode(data)
            if text:
                self.on_data(text)
            return
        self._stop_io()
        asyncio.ensure_future(self._reap())

    def _stop_io(self) -> None:
        if self._reading:
            self._loop.remove_reader(self.fd)
            self._reading = False
        if self._writing:
            self._loop.remove_writer(self.fd)
            self._writing = False

    async def _reap(self) -> None:
        """Collect the child's exit code, close the terminal, report the exit. Once."""
        if self._reaped:
            return
        self._reaped = True
        code = -1
        try:
            for _ in range(int(KILL_GRACE_S / 0.05)):  # it is usually on its way out already
                pid, status = os.waitpid(self.pid, os.WNOHANG)
                if pid:
                    code = os.waitstatus_to_exitcode(status)
                    break
                await asyncio.sleep(0.05)
            else:
                self._signal(signal.SIGKILL)
                _, status = await asyncio.to_thread(os.waitpid, self.pid, 0)
                code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.exited.set()
        self.on_exit(code)

    def write(self, text: str) -> None:
        if self.exited.is_set():
            return
        self._pending = (self._pending + text.encode())[-VIEWER_BACKLOG_CHARS:]
        self._flush()

    def _flush(self) -> None:
        while self._pending:
            try:
                n = os.write(self.fd, self._pending)
            except BlockingIOError:
                if not self._writing:
                    self._loop.add_writer(self.fd, self._flush)
                    self._writing = True
                return
            except OSError:
                self._pending = b""
                break
            self._pending = self._pending[n:]
        if self._writing:
            self._loop.remove_writer(self.fd)
            self._writing = False

    def resize(self, cols: int, rows: int) -> None:
        import fcntl
        import termios

        self.size = (cols, rows)
        if self.fd >= 0 and not self.exited.is_set():
            try:
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except OSError:
                pass

    def _signal(self, sig) -> None:
        try:
            os.killpg(self.pid, sig)  # the child leads its own session and process group
        except (ProcessLookupError, PermissionError):
            pass

    async def _exits_within(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.exited.wait(), seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def kill(self) -> None:
        if self.exited.is_set():
            return
        self._signal(signal.SIGHUP)
        if await self._exits_within(KILL_GRACE_S):
            return
        self._signal(signal.SIGKILL)
        if await self._exits_within(KILL_GRACE_S):
            return
        # A process outside the group (a job bash moved to its own group, a
        # daemon) still holds the terminal open, so no end of file comes:
        # stop waiting for it and close our side.
        self._stop_io()
        await self._reap()


class _WindowsPty:
    """A child on ConPTY (pywinpty). Its reads block, so a thread pumps them
    into the event loop."""

    def __init__(self, argv, cwd, cols, rows, on_data, on_exit):
        self.argv, self.cwd, self.on_data, self.on_exit = list(argv), cwd, on_data, on_exit
        self.size = (cols, rows)
        self.proc = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.exited = asyncio.Event()

    def start(self) -> None:
        try:
            from winpty import PtyProcess
        except ImportError as e:
            raise RuntimeError("the terminal needs pywinpty on Windows: pip install pywinpty") from e
        cols, rows = self.size
        self.proc = PtyProcess.spawn(self.argv, cwd=self.cwd, env=shell_env(), dimensions=(rows, cols))
        self._loop = asyncio.get_running_loop()
        threading.Thread(target=self._pump, name="mrouteagent-terminal", daemon=True).start()

    def _pump(self) -> None:
        while True:
            try:
                text = self.proc.read(65536)
            except (EOFError, OSError):
                break
            except Exception:  # noqa: BLE001 - a broken pty ends the shell, never the service
                log.exception("terminal read failed")
                break
            if text:
                self._loop.call_soon_threadsafe(self.on_data, text)
        try:
            code = self.proc.wait()
        except Exception:  # noqa: BLE001
            code = self.proc.exitstatus if self.proc.exitstatus is not None else -1
        self._loop.call_soon_threadsafe(self._finish, -1 if code is None else int(code))

    def _finish(self, code: int) -> None:
        self.exited.set()
        self.on_exit(code)

    def write(self, text: str) -> None:
        if self.proc is not None and not self.exited.is_set():
            try:
                self.proc.write(text)
            except Exception:  # noqa: BLE001 - the shell is on its way out
                pass

    def resize(self, cols: int, rows: int) -> None:
        self.size = (cols, rows)
        if self.proc is not None and not self.exited.is_set():
            try:
                self.proc.setwinsize(rows, cols)
            except Exception:  # noqa: BLE001
                pass

    async def kill(self) -> None:
        if self.proc is None or self.exited.is_set():
            return
        try:
            self.proc.terminate(force=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.wait_for(self.exited.wait(), KILL_GRACE_S * 2)
        except asyncio.TimeoutError:
            self._finish(-1)


class Viewer:
    """One connected browser tab. Messages wait in a queue its WebSocket
    drains; output runs into the output already waiting, so a slow viewer
    holds one growing string, trimmed from the front, not a pile of frames."""

    def __init__(self, token_id: int):
        self.token_id = token_id
        self.items: deque[dict] = deque()
        self.wake = asyncio.Event()

    def put(self, item: dict) -> None:
        # the replay stays its own frame: the page ignores its answers to old queries
        if (item["type"] == "output" and not item.get("replay") and self.items
                and self.items[-1]["type"] == "output" and not self.items[-1].get("replay")):
            last = self.items[-1]
            last["data"] = (last["data"] + item["data"])[-VIEWER_BACKLOG_CHARS:]
        else:
            self.items.append(dict(item))
        self.wake.set()

    def close(self, code: int) -> None:
        self.items.append({"type": "close", "code": code})
        self.wake.set()


class TerminalHub:
    def __init__(self, cwd: str | Path | None = None):
        self.cwd = str(cwd or Path.home())
        self._shells: list[Shell] | None = None
        self.viewers: set[Viewer] = set()
        self.size = (80, 24)
        self.shell_id: str | None = None  # the running shell, or the one last chosen
        self.exit_code: int | None = None
        self._pty = None
        self._gen = 0  # bumped per shell, so a replaced shell's late output and exit are ignored
        self._backlog: list[str] = []
        self._backlog_len = 0
        self._lock: asyncio.Lock | None = None
        # The viewer whose automatic input goes to the shell. Every connected
        # xterm answers the shell's queries (device attributes, cursor position);
        # only one answer may reach it, so only the one who acted last answers.
        self._lead: Viewer | None = None

    # -- state -----------------------------------------------------------------
    @property
    def shells(self) -> list[Shell]:
        if self._shells is None:
            self._shells = available_shells()
        return self._shells

    @property
    def running(self) -> bool:
        return self._pty is not None and not self._pty.exited.is_set()

    def snapshot(self) -> dict:
        return {"shell": self.shell_id, "running": self.running, "exit_code": self.exit_code}

    def backlog(self) -> str:
        return "".join(self._backlog)[-BACKLOG_CHARS:]

    def _broadcast(self, item: dict) -> None:
        for viewer in list(self.viewers):
            viewer.put(item)

    def _lock_(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # -- the shell -------------------------------------------------------------
    def _on_data(self, gen: int, text: str) -> None:
        if gen != self._gen:
            return
        self._backlog.append(text)
        self._backlog_len += len(text)
        if self._backlog_len > 2 * BACKLOG_CHARS:
            kept = self.backlog()
            self._backlog, self._backlog_len = [kept], len(kept)
        self._broadcast({"type": "output", "data": text})

    def _on_exit(self, gen: int, code: int) -> None:
        if gen != self._gen:
            return
        self.exit_code = code
        self._broadcast({"type": "state", **self.snapshot()})

    def _pick(self, shell_id: str | None) -> Shell:
        shells = self.shells
        if not shells:
            raise RuntimeError("no shell was found on this machine")
        for wanted in (shell_id, self.shell_id):
            for shell in shells:
                if shell.id == wanted:
                    return shell
        return shells[0]

    async def start(self, shell_id: str | None = None) -> None:
        """Start a shell, replacing the running one: the chosen shell, else the
        one last chosen, else the default."""
        async with self._lock_():
            shell = self._pick(shell_id)
            await self._end_locked()
            self._gen += 1
            gen = self._gen
            backend = _WindowsPty if IS_WINDOWS else _PosixPty
            pty = backend(shell.argv, self.cwd, *self.size,
                          on_data=lambda text: self._on_data(gen, text),
                          on_exit=lambda code: self._on_exit(gen, code))
            self._backlog, self._backlog_len = [], 0
            self.shell_id, self.exit_code = shell.id, None
            try:
                pty.start()
            except Exception as e:
                self._pty = None
                self.exit_code = -1
                self._broadcast({"type": "state", **self.snapshot(), "reset": True})
                raise RuntimeError(f"could not start {shell.label}: {e}") from e
            self._pty = pty
            self._broadcast({"type": "state", **self.snapshot(), "reset": True})

    async def stop(self) -> None:
        """End the shell. Viewers stay connected and see it ended."""
        async with self._lock_():
            if not self.running:
                return
            self._gen += 1  # the exit below is ours: report it once, as stopped
            await self._end_locked()
            self.exit_code = None
            self._broadcast({"type": "state", **self.snapshot(), "stopped": True})

    async def _end_locked(self) -> None:
        pty, self._pty = self._pty, None
        if pty is not None:
            self._gen += 1
            await pty.kill()

    def write(self, text: str) -> None:
        if self.running:
            self._pty.write(text[:MAX_INPUT_CHARS])

    def input(self, viewer: Viewer, text: str, auto: bool = False) -> None:
        """Input from a viewer. `auto` marks what its xterm sent by itself (an
        answer to a query), which only the lead viewer passes on."""
        if auto and self._lead is not viewer and self._lead in self.viewers:
            return
        self._lead = viewer
        self.write(text)

    def resize(self, cols, rows) -> None:
        try:
            cols, rows = max(2, min(int(cols), 1000)), max(1, min(int(rows), 500))
        except (TypeError, ValueError):
            return
        self.size = (cols, rows)
        if self._pty is not None:
            self._pty.resize(cols, rows)

    async def close(self) -> None:
        """The service is stopping: end the shell and every connection."""
        for viewer in list(self.viewers):
            viewer.close(1001)
        async with self._lock_():
            await self._end_locked()

    # -- viewers ---------------------------------------------------------------
    def attach(self, token_id: int) -> Viewer:
        viewer = Viewer(token_id)
        viewer.put({"type": "hello", "shells": [{"id": s.id, "label": s.label} for s in self.shells],
                    "default": self.shells[0].id if self.shells else None, **self.snapshot()})
        replay = self.backlog()
        if replay:
            viewer.put({"type": "output", "data": replay, "replay": True})
        self.viewers.add(viewer)
        if self._lead not in self.viewers:
            self._lead = viewer
        return viewer

    def detach(self, viewer: Viewer) -> None:
        self.viewers.discard(viewer)
        if self._lead is viewer:
            self._lead = next(iter(self.viewers), None)

    def revoke(self, token_id: int) -> None:
        """The token lost the terminal or was deleted: drop its connections.
        The shell keeps running for everyone else."""
        for viewer in list(self.viewers):
            if viewer.token_id == token_id:
                viewer.close(CLOSE_FORBIDDEN)

    async def serve(self, ws, token_id: int, first: dict, allowed: Callable[[], bool]) -> None:
        """Run one accepted, authenticated WebSocket until either side ends it.
        `allowed` re-checks the token before every message it sends."""
        viewer = self.attach(token_id)
        self.resize(first.get("cols"), first.get("rows"))
        if not self.running:  # entering the page starts a shell when none runs
            try:
                await self.start()
            except RuntimeError as e:
                viewer.put({"type": "error", "message": str(e)})
        sender = asyncio.ensure_future(self._send(ws, viewer))
        receiver = asyncio.ensure_future(self._receive(ws, viewer, allowed))
        try:
            await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.detach(viewer)
            for task in (sender, receiver):
                task.cancel()
            await asyncio.gather(sender, receiver, return_exceptions=True)

    async def _send(self, ws, viewer: Viewer) -> None:
        while True:
            await viewer.wake.wait()
            viewer.wake.clear()
            while viewer.items:
                item = viewer.items.popleft()
                if item["type"] == "close":
                    await ws.close(code=item["code"])
                    return
                await ws.send_text(json.dumps(item, ensure_ascii=False))

    async def _receive(self, ws, viewer: Viewer, allowed: Callable[[], bool]) -> None:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            try:
                msg = json.loads(message.get("text") or "")
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if not allowed():
                viewer.close(CLOSE_FORBIDDEN)
                return
            kind = msg.get("type")
            if kind == "input":
                self.input(viewer, str(msg.get("data") or ""), auto=bool(msg.get("auto")))
                continue
            self._lead = viewer  # starting, stopping, resizing: this one is at the keyboard
            if kind == "resize":
                self.resize(msg.get("cols"), msg.get("rows"))
            elif kind == "start":
                try:
                    await self.start(msg.get("shell") or None)
                except RuntimeError as e:
                    viewer.put({"type": "error", "message": str(e)})
            elif kind == "stop":
                await self.stop()
