"""LoopLagMonitor -- how late an asyncio event loop runs its callbacks, and what held it. Stdlib only.

One `async def` that runs CPU-bound code without awaiting holds the whole loop: every other request,
timer and health probe waits behind it, and the process's own log goes silent for exactly as long.
From outside that looks like a network fault or a dead process; from inside nothing can say so
while it happens, because saying so needs the loop. This module measures it and names the holder.

TWO HALVES:

- the SAMPLER, a task on the loop: it sleeps `interval_s`, and how LATE it wakes is the lag (the
  usual sleep-drift measure). It keeps the last lag, a rolling maximum over `window_s`, the number
  of stalls (a lag of at least `stall_s`) and the stalled seconds summed. `snapshot()` reads them;
  `LagSnapshot.gauges(prefix)` turns them into `daemon.gauges` readings.
- the WATCHER, a daemon thread (`watch=True`, the default): every `check_s` it asks whether the
  sampler is about to be a stall (overdue by `stall_s - check_s`, so a hold that ends inside the
  last check is not missed), and then it captures, WHILE THE LOOP IS STILL HELD, the loop thread's
  stack and the work in flight (`track()`, `LagTrackingMiddleware`). By the time the sampler wakes
  the code that held the loop has usually returned, so this capture is the only place the culprit
  is named. The sampler hands it to `on_stall` with the lag it measured.

WHAT A NUMBER MEANS. A hold of H seconds is seen as a lag between H - interval_s and H. The rolling
maximum is what a scraper should alert on: an exposition served on the same loop cannot answer
during the hold, and answers afterwards with the maximum, so `window_s` must be longer than the
scraper's interval plus its timeout or a stall between two scrapes leaves no trace in it. The two
counters keep every stall whatever the window.

UNKNOWN IS NOT ZERO. Before the first sample, and once the sampler has stopped for a whole window,
the lag readings are None (a renderer writes NaN), and `running` is False: a sampler that died must
not read as a loop that is never late.

The watcher reads the stack through `sys._current_frames()` (CPython); where that is missing the
stall is still counted and reported, with `stack=None`. A hold inside C code that keeps the GIL
blocks the watcher too, and the capture lands when the GIL is released.

NEVER RAISES INTO THE LOOP: an `on_stall` that raises is counted (`on_stall_failures`) and the
first failure is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import math
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from platform_kit.daemon.gauges import Gauge, Total

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator, MutableMapping

__all__ = [
    "DEFAULT_INTERVAL_S",
    "DEFAULT_STALL_S",
    "DEFAULT_WINDOW_S",
    "LagSnapshot",
    "LagTrackingMiddleware",
    "LoopLagMonitor",
    "Stall",
]

#: stdlib logging, so the module imports with no extra (structlog renders it where installed)
log: logging.Logger = logging.getLogger("platform_kit.daemon.loop_lag")

DEFAULT_INTERVAL_S = 0.25
DEFAULT_WINDOW_S = 120.0
DEFAULT_STALL_S = 1.0
#: How many in-flight labels a Stall carries (newest first: nothing STARTS while the loop is held,
#: so the holder is among the most recent).
MAX_IN_FLIGHT = 20
#: How many of the innermost frames of the loop thread's stack a Stall carries.
STACK_LIMIT = 40


@dataclass(frozen=True)
class Stall:
    """One stall: the loop ran a callback at least `stall_s` late.

    `in_flight` is the tracked work at the moment of capture, newest first, each `label (age s)`.
    `stack` is the loop thread's stack while it was held, or None (no watcher, no frame access, or
    the hold ended before the watcher looked). `caught_while_held` says which: True means the
    capture was taken during the hold, so the innermost frames ARE the code that held it.
    """

    lag_s: float
    in_flight: tuple[str, ...]
    stack: str | None
    caught_while_held: bool


@dataclass(frozen=True)
class LagSnapshot:
    """The sampler's readings at one moment. Lags are seconds; None = no sample (unknown, never 0)."""

    running: bool
    last_s: float | None
    window_max_s: float | None
    window_s: float
    samples: int
    stalls: int
    stalled_s: float
    on_stall_failures: int

    def gauges(self, prefix: str, labels: dict[str, str] | None = None) -> list[Gauge]:
        """The readings as `daemon.gauges` values, every name under `prefix`:

        `<prefix>_lag_sampler_up` 1/0, `<prefix>_lag_seconds` (last), `<prefix>_lag_max_seconds`
        (rolling maximum), and the counters `<prefix>_stalls_total`, `<prefix>_stalled_seconds_total`
        (this process's running totals).
        """
        return [
            Gauge(f"{prefix}_lag_sampler_up", 1.0 if self.running else 0.0, labels),
            Gauge(f"{prefix}_lag_seconds", self.last_s, labels),
            Gauge(f"{prefix}_lag_max_seconds", self.window_max_s, labels),
            Total(f"{prefix}_stalls_total", float(self.stalls), labels),
            Total(f"{prefix}_stalled_seconds_total", self.stalled_s, labels),
        ]


def _positive(name: str, value: float) -> float:
    if not (isinstance(value, int | float) and math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a positive finite number of seconds, got {value!r}")
    return float(value)


@dataclass(frozen=True)
class _Capture:
    """What the watcher took while the loop was held; the Stall is built from it after."""

    frames: traceback.StackSummary | None
    in_flight: tuple[str, ...]


class LoopLagMonitor:
    """The lag sampler for ONE event loop, and its watcher thread. Every fact is an argument."""

    def __init__(
        self,
        *,
        interval_s: float = DEFAULT_INTERVAL_S,
        window_s: float = DEFAULT_WINDOW_S,
        stall_s: float = DEFAULT_STALL_S,
        watch: bool = True,
        check_s: float | None = None,
        on_stall: Callable[[Stall], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = _positive("interval_s", interval_s)
        self._window = _positive("window_s", window_s)
        self._stall = _positive("stall_s", stall_s)
        if self._window < self._interval:
            raise ValueError(f"window_s ({window_s}) must cover at least one interval_s ({interval_s})")
        self._check = _positive("check_s", check_s) if check_s is not None else min(self._interval, self._stall / 4)
        self._watch = watch
        self._on_stall = on_stall
        self._clock = clock
        self._lock = threading.Lock()
        self._ids = itertools.count()
        self._flight: dict[int, tuple[float, str]] = {}
        # (time, lag) with lags strictly decreasing front to back: the front is the window's maximum
        self._recent: deque[tuple[float, float]] = deque()
        self._last: float | None = None
        self._samples = 0
        self._stalls = 0
        self._stalled_s = 0.0
        self._hook_failures = 0
        self._running = 0
        self._task: asyncio.Task[None] | None = None
        self._seq = 0
        self._due: float | None = None  # when the current sleep should end; None = not sleeping
        self._capture: tuple[int, _Capture] | None = None
        self._loop_thread: int | None = None

    # -- lifecycle -------------------------------------------------------------------------------
    def start(self) -> asyncio.Task[None]:
        """Start the sampler on the running loop (idempotent: a live task is returned as is)."""
        if self._task is not None and not self._task.done():
            return self._task
        self._task = asyncio.get_running_loop().create_task(self.run(), name="loop-lag-sampler")
        return self._task

    async def stop(self) -> None:
        """Cancel the task `start()` made and wait for it."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def run(self) -> None:
        """The sampler, for process life (a caller that owns its tasks may await this directly)."""
        self._loop_thread = threading.get_ident()
        stop = threading.Event()
        if self._watch:
            threading.Thread(target=self._watch_loop, args=(stop,), name="loop-lag-watcher", daemon=True).start()
        self._running += 1
        try:
            while True:
                start = self._clock()
                with self._lock:
                    self._seq += 1
                    seq = self._seq
                    self._due = start + self._interval
                await asyncio.sleep(self._interval)
                woke = self._clock()
                with self._lock:
                    self._due = None
                    capture = self._capture[1] if self._capture is not None and self._capture[0] == seq else None
                    self._capture = None
                self._record(woke, max(0.0, woke - start - self._interval), capture)
        finally:
            self._running -= 1
            with self._lock:
                self._due = None
            stop.set()

    # -- the in-flight registry ------------------------------------------------------------------
    @contextlib.contextmanager
    def track(self, label: str) -> Iterator[None]:
        """Mark `label` as in flight for the block, so a stall during it names it."""
        key = next(self._ids)
        with self._lock:
            self._flight[key] = (self._clock(), label)
        try:
            yield
        finally:
            with self._lock:
                self._flight.pop(key, None)

    def in_flight(self) -> tuple[str, ...]:
        """The tracked work now, newest first, as `label (age s)`; at most MAX_IN_FLIGHT."""
        with self._lock:
            items = sorted(self._flight.values(), reverse=True)[:MAX_IN_FLIGHT]
        now = self._clock()
        return tuple(f"{label} ({now - t0:.1f}s)" for t0, label in items)

    # -- readings --------------------------------------------------------------------------------
    def snapshot(self) -> LagSnapshot:
        """The readings now. Safe from any thread."""
        with self._lock:
            self._trim(self._clock())
            window_max = self._recent[0][1] if self._recent else None
            return LagSnapshot(
                running=self._running > 0,
                last_s=self._last if window_max is not None else None,
                window_max_s=window_max,
                window_s=self._window,
                samples=self._samples,
                stalls=self._stalls,
                stalled_s=self._stalled_s,
                on_stall_failures=self._hook_failures,
            )

    # -- internals -------------------------------------------------------------------------------
    def _trim(self, now: float) -> None:
        while self._recent and self._recent[0][0] < now - self._window:
            self._recent.popleft()

    def _record(self, now: float, lag: float, capture: _Capture | None) -> None:
        with self._lock:
            self._samples += 1
            self._last = lag
            while self._recent and self._recent[-1][1] <= lag:
                self._recent.pop()
            self._recent.append((now, lag))
            self._trim(now)
            if lag < self._stall:
                return
            self._stalls += 1
            self._stalled_s += lag
        if capture is not None:
            stack = "".join(capture.frames.format()) if capture.frames is not None else None
            stall = Stall(lag_s=lag, in_flight=capture.in_flight, stack=stack, caught_while_held=True)
        else:
            stall = Stall(lag_s=lag, in_flight=self.in_flight(), stack=None, caught_while_held=False)
        if self._on_stall is None:
            return
        try:
            self._on_stall(stall)
        except Exception:
            self._hook_failures += 1
            if self._hook_failures == 1:
                log.warning("loop_lag on_stall hook raised (counted from now on)", exc_info=True)

    def _watch_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self._check):
            with self._lock:
                due, seq = self._due, self._seq
                taken = self._capture is not None and self._capture[0] == seq
            # capture one check EARLY: the watcher looks every check_s, so waiting for the full
            # stall_s could miss a hold that ends inside the last check; the sampler reports the
            # capture only if the lag it measures is a stall
            if due is None or taken or self._clock() - due < self._stall - self._check:
                continue
            capture = _Capture(frames=self._loop_frames(), in_flight=self.in_flight())
            with self._lock:
                if self._seq == seq and self._due is not None:
                    self._capture = (seq, capture)

    def _loop_frames(self) -> traceback.StackSummary | None:
        """The loop thread's innermost frames, WITHOUT their source lines: reading source files
        here would wait on the GIL the held loop is contending for, once per file, and the hold can
        end first. The lines are read when the Stall is built, on the loop, after the hold."""
        current: Callable[[], dict[int, Any]] | None = getattr(sys, "_current_frames", None)
        if current is None or self._loop_thread is None:
            return None
        frame = current().get(self._loop_thread)
        if frame is None:
            return None
        summary = traceback.StackSummary.extract(traceback.walk_stack(frame), limit=STACK_LIMIT, lookup_lines=False)
        summary.reverse()
        return summary


class LagTrackingMiddleware:
    """A pure ASGI middleware: every http and websocket request is `track()`ed for its whole life,
    so a stall names the request that held the loop. `label(scope)` defaults to `METHOD path`."""

    def __init__(
        self,
        app: Callable[..., Awaitable[Any]],
        monitor: LoopLagMonitor,
        label: Callable[[MutableMapping[str, Any]], str] | None = None,
    ) -> None:
        self.app: Callable[..., Awaitable[Any]] = app
        self.monitor: LoopLagMonitor = monitor
        self.label: Callable[[MutableMapping[str, Any]], str] = label or _default_label

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        with self.monitor.track(self.label(scope)):
            await self.app(scope, receive, send)


def _default_label(scope: MutableMapping[str, Any]) -> str:
    return f"{scope.get('method', 'WS')} {scope.get('path', '?')}"
