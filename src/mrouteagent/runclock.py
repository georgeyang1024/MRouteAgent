"""The run clock (ADR 0103): a turn's time limit and its delivery time count the
time it actually ran. The hours a computer sleeps, or a virtual machine such as
WSL is paused, do not count.

`time.time()` is wall-clock time: a night asleep moves it a night ahead, and a
turn that was running when the lid closed is over its limit the moment the
machine wakes. The monotonic clock does not count a suspend on Linux (WSL and
Docker included) or macOS, so it is used there. On Windows `time.monotonic()`
may count it, so the clock is QueryUnbiasedInterruptTime, which leaves out
sleep and hibernation.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any, Awaitable, Callable


def _windows_clock() -> Callable[[], float]:
    import ctypes

    query = ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime
    query.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    query.restype = ctypes.c_int

    def clock() -> float:
        ticks = ctypes.c_ulonglong()  # in 100-nanosecond units
        return ticks.value / 1e7 if query(ctypes.byref(ticks)) else time.monotonic()

    return clock


def _pick() -> Callable[[], float]:
    if sys.platform == "win32":
        try:
            return _windows_clock()
        except (OSError, AttributeError):
            pass
    return time.monotonic


now: Callable[[], float] = _pick()


class LimitClock:
    """One turn's limit clock on the run clock (ADR 0103, 0126). `reset` starts
    the limit over from now — when the task reads an appended caller message —
    and wakes whoever watches the hard backstop through `event`."""

    def __init__(self):
        self.since = now()
        self.event: Any = None

    def ran(self) -> float:
        return now() - self.since

    def reset(self) -> None:
        self.since = now()
        if self.event is not None:
            self.event.set()


async def wait_for(aw: Awaitable[Any], timeout: float | None) -> Any:
    """`asyncio.wait_for` on the run clock: raises asyncio.TimeoutError once
    `timeout` seconds of running time have passed, cancelling what it waits
    for. The event loop's own timer may count a sleep; when it fires early,
    the time left is read again from the run clock and the wait goes on."""
    if timeout is None:
        return await aw
    inner = asyncio.ensure_future(aw)
    end = now() + timeout
    try:
        while True:
            left = end - now()
            if left <= 0:
                inner.cancel()
                await asyncio.gather(inner, return_exceptions=True)
                raise asyncio.TimeoutError
            done, _ = await asyncio.wait({inner}, timeout=left)
            if done:
                return inner.result()
    except asyncio.CancelledError:
        inner.cancel()
        await asyncio.gather(inner, return_exceptions=True)
        raise
