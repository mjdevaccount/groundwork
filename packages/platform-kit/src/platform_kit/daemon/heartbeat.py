"""HeartbeatFile -- the liveness file a supervisor's healthcheck reads. Stdlib only.

A wedged worker and a healthy idle one look the same from outside unless something inside proves
the WORK loop turns. The process touches a file from its liveness point; a healthcheck (a compose
`healthcheck`, a Kubernetes exec probe, `python -m platform_kit.daemon.heartbeat`) fails when the
file's mtime goes stale. Two liveness styles, chosen per process:

- A SYNC loop calls `beat()` inside the loops that always iterate (poll, flush, gate ticks). It is
  throttled (`min_interval_s`, default 5 s) so a hot loop does not spend its time on file IO.
- An ASYNC process calls `start_task()` once from inside its running event loop: a ticker task
  that beats every `interval_s`. Its work awaits can legitimately block for minutes, so an in-loop
  beat would false-alarm; the task proves the process and its event loop are alive.

THE TICKER WRITES OFF THE LOOP (0.41.0). `open(path, "w")` truncates, and on an ext4 overlay under
host I/O pressure the truncate waits on the filesystem journal: 1-3 s in one consumer (2026-12-05,
every one of 21 event-loop stalls in three daemons in 24 h was this open, gc 0 s). Written inline,
the liveness ticker was the thing holding the loop it reports on. `run()` now awaits the write on a
worker thread (`asyncio.to_thread`) and runs the hook back on the loop thread, where a hook that
schedules loop work (a gauge publisher) expects to be. A write slower than `slow_write_s` is counted
(`slow_writes`, `last_write_s`) and logged, so a disk stall the loop no longer feels stays readable.

THE FILE IS A HEARTBEAT ONLY WHEN SOMETHING OUTSIDE READS IT. A healthcheck alone is visibility
(nothing pages on a container's health state by default), so the injected `on_beat` hook is the
place to land a scraped twin: a gauge row a metrics endpoint renders as an age, which an alert
rule watches. The hook runs after every write that was not throttled.

NEVER RAISES. A full disk or a read-only filesystem must not kill the loop whose liveness it is
reporting: the healthcheck going stale IS the alert. A failed write and a failed hook are counted
(`write_failures`, `hook_failures`) and the first of each is logged, so a beat that never lands is
readable from inside the process too.

The file holds the unix time of the write, as an integer; a reader may use either it or the mtime
(`age_s` reads the mtime, which is what a one-line shell healthcheck reads).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

#: stdlib logging, so the module imports with no extra (structlog renders it where installed)
log: logging.Logger = logging.getLogger("platform_kit.daemon.heartbeat")

DEFAULT_MIN_INTERVAL_S = 5.0
DEFAULT_TASK_INTERVAL_S = 10.0
#: a write this slow is a disk stall worth a log line (a healthy tmpfs/ext4 write is microseconds)
DEFAULT_SLOW_WRITE_S = 1.0


class HeartbeatFile:
    """The liveness file for one process. Every fact (path, hook, clocks) is an argument."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        on_beat: Callable[[], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        slow_write_s: float = DEFAULT_SLOW_WRITE_S,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        if min_interval_s < 0:
            raise ValueError(f"min_interval_s must be >= 0, got {min_interval_s!r}")
        if slow_write_s < 0:
            raise ValueError(f"slow_write_s must be >= 0, got {slow_write_s!r}")
        self._slow_write_s = slow_write_s
        self._timer = timer
        self._path = Path(path)
        self._min_interval_s = min_interval_s
        self._on_beat = on_beat
        self._clock = clock
        self._wall = wall
        self._last: float | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        #: beats that wrote the file
        self.beats: int = 0
        #: beats whose file write raised OSError (the first is logged)
        self.write_failures: int = 0
        #: beats whose `on_beat` hook raised (the first is logged)
        self.hook_failures: int = 0
        #: writes that took at least `slow_write_s` (each is logged: a disk stall, rate-bound by the beat)
        self.slow_writes: int = 0
        #: seconds the last write took (None before the first)
        self.last_write_s: float | None = None

    @property
    def path(self) -> Path:
        """The file the healthcheck reads."""
        return self._path

    def beat(self, min_interval_s: float | None = None) -> bool:
        """Touch the file and run the hook, at most once per `min_interval_s` (the instance's when
        None). True when the file was written; False when throttled or the write failed. Never raises
        an Exception."""
        if not self._due(min_interval_s):
            return False
        wrote = self._write()
        self._run_hook()
        return wrote

    async def abeat(self, min_interval_s: float | None = None) -> bool:
        """`beat()` for code on an event loop: the file write runs on a worker thread, so a write the
        filesystem holds for seconds never holds the loop; the hook runs after it on the loop thread."""
        if not self._due(min_interval_s):
            return False
        wrote = await asyncio.to_thread(self._write)
        self._run_hook()
        return wrote

    def _due(self, min_interval_s: float | None) -> bool:
        interval = self._min_interval_s if min_interval_s is None else min_interval_s
        now = self._clock()
        if self._last is not None and now - self._last < interval:
            return False
        self._last = now  # a failing write is throttled too: a broken disk is not retried in a hot loop
        return True

    def _write(self) -> bool:
        started = self._timer()
        try:
            self._path.write_text(str(int(self._wall())), encoding="ascii")
        except OSError:
            self.write_failures += 1
            if self.write_failures == 1:
                log.warning("heartbeat_write_failed path=%s", self._path, exc_info=True)
            return False
        finally:
            self._time_write(self._timer() - started)
        self.beats += 1
        return True

    def _time_write(self, took: float) -> None:
        self.last_write_s = took
        if took >= self._slow_write_s:
            self.slow_writes += 1
            log.warning("heartbeat_write_slow path=%s write_s=%.3f", self._path, took)

    def _run_hook(self) -> None:
        if self._on_beat is None:
            return
        try:
            self._on_beat()
        except Exception:  # the hook is telemetry ABOUT liveness; it must never cost the loop its liveness
            self.hook_failures += 1
            if self.hook_failures == 1:
                log.warning("heartbeat_hook_failed path=%s", self._path, exc_info=True)

    async def run(self, interval_s: float = DEFAULT_TASK_INTERVAL_S) -> None:
        """Beat every `interval_s`, unthrottled, until cancelled. The write is off the loop (`abeat`)."""
        while True:
            await self.abeat(min_interval_s=0.0)
            await asyncio.sleep(interval_s)

    def start_task(self, interval_s: float = DEFAULT_TASK_INTERVAL_S) -> asyncio.Task[None]:
        """Spawn `run()` on the RUNNING event loop and hold a reference to it.

        Called outside a running loop this raises RuntimeError: a ticker scheduled on a loop that
        never runs would be a heartbeat that never beats. The reference is held because the event
        loop keeps only a weak one, so a task nobody holds can be collected mid-run.
        """
        task = asyncio.get_running_loop().create_task(self.run(interval_s), name=f"heartbeat:{self._path}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task


def age_s(path: str | os.PathLike[str], *, now: float | None = None) -> float | None:
    """Seconds since `path` was last written (its mtime), or None when it is absent or unreadable.

    None is unknown, never fresh: a healthcheck reads it as unhealthy.
    """
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return None
    return (time.time() if now is None else now) - mtime


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m platform_kit.daemon.heartbeat PATH MAX_AGE_S`: 0 fresh, 1 stale, 2 absent or unreadable."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: python -m platform_kit.daemon.heartbeat PATH MAX_AGE_S", file=sys.stderr)
        return 2
    try:
        limit = float(args[1])
    except ValueError:
        limit = math.nan
    if not math.isfinite(limit) or limit <= 0:  # nan would read every age as fresh
        print(f"MAX_AGE_S must be a positive finite number, got {args[1]!r}", file=sys.stderr)
        return 2
    age = age_s(args[0])
    if age is None:
        print(f"{args[0]}: absent or unreadable", file=sys.stderr)
        return 2
    if age >= limit:
        print(f"{args[0]}: stale, {age:.0f}s >= {limit:g}s", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    sys.exit(main())
