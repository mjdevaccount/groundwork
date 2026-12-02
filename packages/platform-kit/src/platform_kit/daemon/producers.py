"""SharedProducers: a compute-once cache of live values, one background task per key (stdlib).

N readers of the same key share ONE producer, which rebuilds the value every `cadence` seconds; a
reader marks a read and gets the latest value. A producer no reader has touched for `idle_ttl_s`
retires itself, so a key nobody watches costs nothing. A fresh key's first reader waits up to
`first_wait_s` for the first build (snapshot on connect); after that the value is always warm.

A build that raises keeps the LAST value and logs `build_failed_event` (err + the key's fields);
the idle check still runs on a failed round. The loop is `platform_kit.daemon.cadence.every`.

A build that RETURNS None replaces the value with None (a builder that swallows its own failure
says so that way) and is counted in `stats().empty_builds`.

What fails silently here: a builder that fails every round. It lands as the warning every round and
as `stats().build_failures` / `stats().empty_builds`, running counts the caller renders as counters
for something outside the process to alert on; `stats().running` is how many producers are live.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from platform_kit.daemon.cadence import EventLog, Next, every

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")

IDLE_TTL_S = 90.0
FIRST_WAIT_S = 3.0
POLL_S = 0.1


@dataclass(frozen=True)
class ProducerStats:
    """`running`: producers live now. `build_failures`: builds that raised, `empty_builds`: builds
    that returned None, both since process start."""

    running: int
    build_failures: int
    empty_builds: int


class _Producer(Generic[V]):  # noqa: UP046 -- the 3.11 floor
    __slots__ = ("build", "cadence", "last_read", "latest", "task")

    def __init__(self, build: Callable[[], Awaitable[V | None]], cadence: float) -> None:
        self.latest: V | None = None
        self.build = build
        self.cadence = cadence
        self.last_read = 0.0
        self.task: asyncio.Task[None] | None = None


class SharedProducers(Generic[K, V]):  # noqa: UP046 -- the 3.11 floor
    """One producer per key; `get(key, build, cadence)` is the only read.

    `fields(key)` names a key on the log lines (default: none). The logger and both event names
    are the caller's.
    """

    def __init__(
        self,
        *,
        log: EventLog,
        build_failed_event: str,
        refresh_failed_event: str,
        fields: Callable[[K], Mapping[str, Any]] | None = None,
        idle_ttl_s: float = IDLE_TTL_S,
        first_wait_s: float = FIRST_WAIT_S,
        poll_s: float = POLL_S,
    ) -> None:
        self._log = log
        self._build_failed = build_failed_event
        self._refresh_failed = refresh_failed_event
        self._fields = fields or (lambda _k: {})
        self.idle_ttl_s = idle_ttl_s
        self.first_wait_s = first_wait_s
        self.poll_s = poll_s
        self._producers: dict[K, _Producer[V]] = {}
        self._failures = 0
        self._empty = 0

    def stats(self) -> ProducerStats:
        return ProducerStats(running=len(self._producers), build_failures=self._failures, empty_builds=self._empty)

    def clear(self) -> None:
        """Cancel every producer and forget it (a test seam; a shutdown)."""
        for p in self._producers.values():
            if p.task is not None:
                p.task.cancel()
        self._producers.clear()

    async def _run(self, key: K, p: _Producer[V]) -> None:
        loop = asyncio.get_running_loop()
        fields = dict(self._fields(key))

        async def _refresh() -> Next | None:
            # The failure is caught HERE, not by `every`, so the idle check still runs on a failed
            # round: build, idle check, sleep.
            try:
                p.latest = await p.build()
                if p.latest is None:
                    self._empty += 1
            except Exception as exc:
                self._failures += 1
                self._log.warning(self._build_failed, err=str(exc), **fields)
            if loop.time() - p.last_read > self.idle_ttl_s:
                if self._producers.get(key) is p:
                    del self._producers[key]
                return Next.STOP
            return None

        await every(lambda: p.cadence, _refresh, log=self._log, error_event=self._refresh_failed, **fields)

    async def get(self, key: K, build: Callable[[], Awaitable[V | None]], cadence: float) -> V | None:
        """Ensure `key`'s producer runs, mark a read, return its latest value (None until the first
        build lands, or when the first build is slower than `first_wait_s`)."""
        loop = asyncio.get_running_loop()
        p = self._producers.get(key)
        if p is None or (p.task is not None and p.task.done()):
            p = _Producer(build, cadence)
            p.last_read = loop.time()
            p.task = asyncio.create_task(self._run(key, p))
            self._producers[key] = p
        p.last_read = loop.time()
        if p.latest is None:
            deadline = loop.time() + self.first_wait_s
            while p.latest is None and loop.time() < deadline:
                await asyncio.sleep(self.poll_s)
        return p.latest
