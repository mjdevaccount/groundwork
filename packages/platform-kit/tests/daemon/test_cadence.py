"""cadence: the fan-out, the coalescing loop and the cadence loop.

Each piece's ORDER is behaviour: the default coalesced loop runs before it waits and throttles only
after a wake; `wait_first` + `throttle_on_floor` waits first and throttles after the floor too; a
wake that lands DURING a slow run survives to the next round (the event is cleared before the run,
not after); one consumer's clear() never eats another's wake. The cadence loop keeps its rhythm
through a failing body and never swallows cancellation. Each is recorded through a fake sleep so
the order is the assertion.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.daemon.cadence import Next, WakeFanout, coalesced, every

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class _Done(BaseException):
    """Ends a loop under test. BaseException on purpose: `every` must not swallow it."""


class _Log:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, /, **kw: Any) -> None:
        self.rows.append((event, kw))

    warning = info
    error = info


def _recorder() -> tuple[list[Any], Callable[[float], Awaitable[None]]]:
    trace: list[Any] = []

    async def sleep(s: float) -> None:
        trace.append(("sleep", s))

    return trace, sleep


# -- WakeFanout ---------------------------------------------------------------------------------


def test_fanout_wakes_every_loop_of_the_key_and_no_other() -> None:
    fan = WakeFanout()
    a, b, other = fan.register("k1"), fan.register("k1"), fan.register("k2")
    fan.on_notify(None, 1, "chan", "k1")
    assert a.is_set() and b.is_set() and not other.is_set()
    fan.wake("k3")  # nobody registered: a no-op, never a KeyError
    assert fan.keys() == {"k1", "k2"}


async def test_one_loops_clear_never_eats_anothers_wake() -> None:
    fan = WakeFanout()
    a, b = fan.register("k1"), fan.register("k1")
    fan.wake("k1")
    a.clear()
    assert b.is_set()


# -- coalesced ----------------------------------------------------------------------------------


async def test_default_order_runs_first_and_skips_the_throttle_on_a_floor() -> None:
    trace, sleep = _recorder()
    ev = asyncio.Event()
    ev.set()  # a wake from BEFORE the loop started is cleared by the first run

    async def body() -> None:
        trace.append("run")
        if trace.count("run") == 3:
            raise _Done

    with pytest.raises(_Done):
        await coalesced(ev, body, floor_s=0.01, throttle_s=1.0, sleep=sleep)
    assert trace == ["run", "run", "run"]  # floor wakes only: no throttle sleep at all


async def test_a_wake_during_a_run_survives_to_the_next_round_and_is_throttled() -> None:
    trace, sleep = _recorder()
    ev = asyncio.Event()

    async def body() -> None:
        trace.append("run")
        if trace.count("run") == 1:
            ev.set()  # input landed while we were computing
        if trace.count("run") == 2:
            raise _Done

    with pytest.raises(_Done):
        await coalesced(ev, body, floor_s=30.0, throttle_s=1.0, sleep=sleep)
    assert trace == ["run", ("sleep", 1.0), "run"]


async def test_wait_first_order_throttles_after_the_floor_too() -> None:
    trace, sleep = _recorder()
    ev = asyncio.Event()

    async def body() -> None:
        trace.append("run")
        if trace.count("run") == 2:
            raise _Done

    with pytest.raises(_Done):
        await coalesced(
            ev, body, floor_s=0.01, throttle_s=0.5, wait_first=True, throttle_on_floor=True,
            sleep=sleep,
        )  # fmt: skip
    assert trace == [("sleep", 0.5), "run", ("sleep", 0.5), "run"]


async def test_coalesced_default_sleep_is_asyncio_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    trace, sleep = _recorder()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    ev = asyncio.Event()
    ev.set()

    async def body() -> None:
        trace.append("run")
        ev.set()
        if trace.count("run") == 2:
            raise _Done

    with pytest.raises(_Done):
        await coalesced(ev, body, floor_s=30.0, throttle_s=2.0)
    assert trace == ["run", ("sleep", 2.0), "run"]


# -- every --------------------------------------------------------------------------------------


async def test_every_runs_then_sleeps_and_rereads_a_callable_interval() -> None:
    trace, sleep = _recorder()
    interval = iter([5.0, 30.0])

    async def body() -> None:
        trace.append("run")
        if trace.count("run") == 3:
            raise _Done

    with pytest.raises(_Done):
        await every(lambda: next(interval), body, log=_Log(), error_event="x", sleep=sleep)
    assert trace == ["run", ("sleep", 5.0), "run", ("sleep", 30.0), "run"]


async def test_every_again_skips_the_sleep_and_stop_ends_the_loop() -> None:
    trace, sleep = _recorder()
    script = iter([Next.AGAIN, None, Next.STOP])

    async def body() -> Next | None:
        trace.append("run")
        return next(script)

    await every(2.0, body, log=_Log(), error_event="x", sleep=sleep)
    assert trace == ["run", "run", ("sleep", 2.0), "run"]


async def test_a_raising_body_logs_its_event_and_keeps_the_rhythm() -> None:
    trace, sleep = _recorder()
    log = _Log()

    async def body() -> None:
        trace.append("run")
        if trace.count("run") == 1:
            raise RuntimeError("db gone")
        raise _Done

    with pytest.raises(_Done):
        await every(7.0, body, log=log, error_event="recompute_error", sleep=sleep, key="k1")
    assert trace == ["run", ("sleep", 7.0), "run"]
    assert log.rows == [("recompute_error", {"err": "db gone", "exc_info": True, "key": "k1"})]


async def test_sleep_first_waits_before_every_run_even_after_a_failure_or_again() -> None:
    trace, sleep = _recorder()
    script: list[Any] = [RuntimeError("flush failed"), Next.AGAIN]

    async def body() -> Next | None:
        trace.append("run")
        if not script:
            raise _Done
        nxt = script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt  # type: ignore[no-any-return]

    with pytest.raises(_Done):
        await every(60.0, body, log=_Log(), error_event="x", sleep_first=True, sleep=sleep)
    assert trace == [("sleep", 60.0), "run", ("sleep", 60.0), "run", ("sleep", 60.0), "run"]


async def test_every_never_swallows_cancellation() -> None:
    started = asyncio.Event()

    async def body() -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(every(1.0, body, log=_Log(), error_event="x"))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
