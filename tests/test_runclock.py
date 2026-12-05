"""The run clock (ADR 0103): time limits count the time a turn ran, not the
hours the computer slept. `wait_for` is asyncio.wait_for on that clock."""

import asyncio

import pytest

from mrouteagent import runclock


async def test_wait_for_hands_back_the_result_and_the_error():
    async def answer():
        await asyncio.sleep(0.01)
        return 42

    async def boom():
        raise ValueError("boom")

    assert await runclock.wait_for(answer(), 1) == 42
    assert await runclock.wait_for(answer(), None) == 42
    with pytest.raises(ValueError):
        await runclock.wait_for(boom(), 1)


async def test_wait_for_times_out_and_cancels_what_it_waited_for():
    cancelled = asyncio.Event()

    async def forever():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(asyncio.TimeoutError):
        await runclock.wait_for(forever(), 0.05)
    assert cancelled.is_set()


async def test_time_the_run_clock_did_not_count_does_not_time_out(monkeypatch):
    """While the machine sleeps the event loop's timer may run on; the run
    clock does not, and the wait goes on for the time that is left."""
    monkeypatch.setattr(runclock, "now", lambda: 1000.0)  # frozen: everything since was "asleep"

    async def answer():
        await asyncio.sleep(0.3)
        return "awake"

    assert await runclock.wait_for(answer(), 0.1) == "awake"


async def test_cancelling_the_wait_cancels_what_it_waited_for():
    cancelled = asyncio.Event()

    async def forever():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    outer = asyncio.ensure_future(runclock.wait_for(forever(), 30))
    await asyncio.sleep(0.05)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert cancelled.is_set()
