"""The async loop shapes a long-running process keeps writing by hand (stdlib).

    every       the cadence loop: `body()` every `interval` seconds, forever; a raising body is a
                warning line (err + stack) and the rhythm is unchanged; the body may return
                `Next.AGAIN` (run again now) or `Next.STOP` (end the loop)
    coalesced   the wake-driven loop: run `body`, then wait for a wake (at most `floor_s`) and
                sleep `throttle_s`, so a burst of wakes becomes ONE run
    WakeFanout  per-key "something landed" events, one own event per consumer loop; the wire
                calls `wake(key)` (or `on_notify`, a LISTEN callback whose payload is the key)

Checked first: `aiorun` / `aiojobs` (supervision and job spawning, not a cadence or a coalescing
wait) and tenacity (retries ONE call; these loops keep their rhythm through a failure instead of
backing off). The reconnecting wires that feed a fan-out are `platform_kit.daemon.wake` (extra
`[daemon]`).

What fails silently here: a body that raises every round. That lands as the caller's own
`error_event` warning, with the error and its stack, every interval; the event name is the
caller's, so a log query keyed on it keeps working. Cancellation is never swallowed.
"""

from __future__ import annotations

import asyncio
import enum
from collections.abc import Awaitable, Callable
from typing import Any, Protocol


class EventLog(Protocol):
    """A structlog-style logger: an event name and keyword fields (`structlog.get_logger()` is one)."""

    def info(self, event: str, /, **kw: Any) -> object: ...

    def warning(self, event: str, /, **kw: Any) -> object: ...

    def error(self, event: str, /, **kw: Any) -> object: ...


class Next(enum.Enum):
    """What an `every` body may return besides None (= sleep the interval, then run again)."""

    AGAIN = "again"
    """Run again NOW (a worker draining a queue)."""
    STOP = "stop"
    """End the loop (an idle producer retiring itself)."""


Sleep = Callable[[float], Awaitable[object]]


async def every(
    interval: float | Callable[[], float],
    body: Callable[[], Awaitable[Next | None]],
    *,
    log: EventLog,
    error_event: str,
    sleep_first: bool = False,
    sleep: Sleep | None = None,
    **fields: Any,
) -> None:
    """Run `body()` every `interval` seconds, forever (a callable interval is re-read each round).

    A raising body logs `error_event` with `err`, the stack and `fields`, and the rhythm is
    unchanged. `sleep_first` waits before each run (a flusher whose first fold has nothing to
    fold); then `Next.AGAIN` does not skip the wait. Returns only when the body returns `Next.STOP`.
    """
    nap = sleep or asyncio.sleep

    def _secs() -> float:
        return interval() if callable(interval) else interval

    while True:
        if sleep_first:
            await nap(_secs())
        try:
            nxt = await body()
        except Exception as exc:  # one bad round must never kill the loop
            log.warning(error_event, err=str(exc), exc_info=True, **fields)
            nxt = None
        if nxt is Next.STOP:
            return
        if nxt is not Next.AGAIN and not sleep_first:
            await nap(_secs())


async def _woke(ev: asyncio.Event, floor_s: float) -> bool:
    """Wait for `ev` at most `floor_s`; True = a wake, False = the floor."""
    try:
        await asyncio.wait_for(ev.wait(), timeout=floor_s)
    except TimeoutError:
        return False
    return True


async def coalesced(
    ev: asyncio.Event,
    body: Callable[[], Awaitable[object]],
    *,
    floor_s: float,
    throttle_s: float,
    wait_first: bool = False,
    throttle_on_floor: bool = False,
    sleep: Sleep | None = None,
) -> None:
    """The wake-driven loop: run `body`, wait for `ev` (at most `floor_s`, the quiet-input refresh),
    then sleep `throttle_s` so a burst of wakes becomes ONE run. `ev` is cleared right before each
    run, so a wake DURING a slow run is kept for the next round.

    Defaults: run first, throttle only after a wake. `wait_first=True` waits before the first run;
    `throttle_on_floor=True` throttles after a floor timeout too. `body` handles its own errors: one
    that raises ends this loop, as an unhandled error in the caller's task.
    """
    nap = sleep or asyncio.sleep

    async def _settle() -> None:
        if await _woke(ev, floor_s) or throttle_on_floor:
            await nap(throttle_s)

    if wait_first:
        await _settle()
    while True:
        ev.clear()
        await body()
        await _settle()


class WakeFanout:
    """Per-key "something landed" events, ONE OWN EVENT PER CONSUMER LOOP.

    A shared event lets loop A `clear()` a wake while loop B is mid-run, so B sleeps to its floor
    and misses it. Each loop `register`s once and waits on its own event; the wire calls `wake` (or
    `on_notify`, which has asyncpg's sync listener signature and takes the payload as the key).
    """

    def __init__(self) -> None:
        self._events: dict[str, list[asyncio.Event]] = {}

    def register(self, key: str) -> asyncio.Event:
        ev = asyncio.Event()
        self._events.setdefault(key, []).append(ev)
        return ev

    def wake(self, key: str) -> None:
        for ev in self._events.get(key, ()):
            ev.set()

    def on_notify(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        """A LISTEN callback: the payload IS the key. Does no other work."""
        self.wake(payload)

    def keys(self) -> frozenset[str]:
        """The keys some loop is registered on."""
        return frozenset(self._events)
