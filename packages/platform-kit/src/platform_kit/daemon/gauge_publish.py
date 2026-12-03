"""GaugePublisher: one process's writes into the gauge store, so the store stays true over restarts.

Three rules a writer gets wrong alone, held here once:

  COUNTERS ADD. A `Total` (a running total since this process started) is handed to the store as
  the increment since this process's last LANDED write (`gauges.Increments`): reserved before the
  write, given back when it does not commit, so a restart is an increase and a failed write is not
  lost or counted twice.

  EVERY SERIES IS VOUCHED FOR. A row's `observed_at` means "the last time a live process vouched for
  this row", which is what lets a janitor (`prune_older_than`) delete what no process writes any more.
  An event-written series (a last-dispatch stamp, a family written when a reason CHANGES) would age
  past that window in a quiet week, and the janitor would delete a series a rule still reads. So
  `write` re-writes every series this process has written, with its last value, at least every
  `vouch_s` (the first write only starts the clock).

  ONE BAD SERIES COSTS ONLY ITSELF. A reading the exposition could not render is left out and
  reported (`hooks.refused`); the rest of the batch lands.

`write` (async) NEVER raises: False = not written, reported through `hooks.failed` once per failure
streak's first and on every one after (`first=False`), and `hooks.recovered` when a write lands
again. `write_sync` (a thread with no event loop) RAISES, so its caller decides how loud to be.

The transaction is the caller's: `unit()` opens one and yields an `AsyncTxn` (execute + commit);
`sync_unit()` is a context manager yielding an `Execute` that commits on a clean exit. Standard
library only; `platform_kit.daemon.gauge_session` adapts an async SQLAlchemy session.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from platform_kit.daemon.gauge_store import AsyncGaugeStore, GaugeStore
from platform_kit.daemon.gauges import Gauge, Increments, SeriesKey, series_key, split_renderable
from platform_kit.sqlkit import qualified

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager, AbstractContextManager

    from platform_kit.daemon.gauge_store import Execute

__all__ = ["VOUCH_S", "AsyncTxn", "GaugePublisher", "PublishHooks"]

#: The default re-vouch interval: every series this process wrote is re-written at least this often.
VOUCH_S = 3600.0


class AsyncTxn(Protocol):
    """One open transaction on an event loop: run statements, then commit."""

    async def execute(self, sql: str, params: Mapping[str, Any], /) -> Sequence[Mapping[str, Any]]: ...

    async def commit(self) -> None: ...


def _nothing(*_a: object) -> None:
    return None


@dataclass(frozen=True)
class PublishHooks:
    """What the caller hears. Every hook is optional; none may raise (a raise propagates).

    refused(daemon, why, first)    a reading left out of a write; `first` = this (daemon, why) is new
                                   to this process (a writer ticks often; the reason does not change)
    failed(daemon, exc, first)     a write that did not land; `first` = the first of a failure streak
    recovered(daemon)              the first write that landed after a streak
    retired(row)                   one row a write's `retire=` deleted (daemon, name, labels, observed_at)
    """

    refused: Callable[[str, str, bool], None] = _nothing
    failed: Callable[[str, Exception, bool], None] = _nothing
    recovered: Callable[[str], None] = _nothing
    retired: Callable[[dict[str, Any]], None] = _nothing


class GaugePublisher:
    """A process's gauge writer over one table. Hold ONE per process (its memory is the process's)."""

    def __init__(
        self,
        table: str,
        *,
        unit: Callable[[], AbstractAsyncContextManager[AsyncTxn]] | None = None,
        sync_unit: Callable[[], AbstractContextManager[Execute]] | None = None,
        sync_timeout_s: float | None = None,
        hooks: PublishHooks | None = None,
        vouch_s: float = VOUCH_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.table: str = qualified(table, "gauge table")  # validated now, not at the first write
        self._unit, self._sync_unit, self._sync_timeout_s = unit, sync_unit, sync_timeout_s
        self.hooks: PublishHooks = hooks or PublishHooks()
        self.vouch_s: float = vouch_s
        self._clock = clock
        #: this process's running totals already added to their rows
        self.increments: Increments = Increments()
        self.vouched: dict[SeriesKey, Gauge] = {}  # series -> its last landed reading
        self.last_vouch: dict[str, float] = {}  # daemon -> clock() of its last re-vouch
        self._refused_seen: set[tuple[str, str]] = set()
        self._failing = False

    # -- the vouch ---------------------------------------------------------------------------------
    def revouch_extras(self, daemon: str, gauges: Iterable[Gauge], now: float) -> list[Gauge]:
        """The remembered series of `daemon` this call does not already carry, once every `vouch_s`
        (the first call only starts the clock): their last readings, to re-write at a fresh time."""
        due = now - self.last_vouch.setdefault(daemon, now) >= self.vouch_s
        if not due:
            return []
        self.last_vouch[daemon] = now
        keys = {series_key(daemon, g) for g in gauges}
        return [g for k, g in self.vouched.items() if k[0] == daemon and k not in keys]

    # -- the writes --------------------------------------------------------------------------------
    def _split(self, daemon: str, gauges: Iterable[Gauge]) -> tuple[list[Gauge], list[str]]:
        good, refused = split_renderable(daemon, gauges)
        for why in refused:
            first = (daemon, why) not in self._refused_seen
            self._refused_seen.add((daemon, why))
            self.hooks.refused(daemon, why, first)
        return good, refused

    async def write(self, daemon: str, gauges: Iterable[Gauge], retire: Iterable[Gauge] = ()) -> bool:
        """Write `gauges` for `daemon`, plus any re-vouch due. Never raises; False = not written.

        `retire` names series (name + labels; the value is ignored) this writer has MOVED elsewhere:
        deleted in the same transaction and forgotten by the re-vouch and the increments. A series
        also in `gauges` is written, never retired."""
        if self._unit is None:  # a setup error, still reported the one way a failed write is
            self.note_failure(daemon, RuntimeError("GaugePublisher.write needs `unit=` (an async transaction factory)"))
            return False
        good, refused = self._split(daemon, gauges)
        if refused and not good:
            return False
        keep = {series_key(daemon, g) for g in good}
        gone = {series_key(daemon, g): g for g in retire if series_key(daemon, g) not in keep}
        extras = self.revouch_extras(daemon, good, self._clock())
        rows = good + [g for g in extras if series_key(daemon, g) not in gone]
        # Reserved BEFORE the await (one event loop: no two writes reserve the same count); a counter
        # re-vouched with its last total carries an increment of 0 -- observed_at moves, the count not.
        rows, taken = self.increments.reserve(daemon, rows)
        committed = False
        try:
            async with self._unit() as txn:
                store = AsyncGaugeStore(txn.execute, self.table)
                deleted = await store.retire(daemon, gone.values()) if gone else []
                await store.upsert(daemon, rows)
                await txn.commit()
                committed = True
        except BaseException as exc:  # CancelledError too: uncommitted counts go back
            if not committed:  # committed ones stay landed, so a retry adds 0 for them
                self.increments.undo(taken)
            if not isinstance(exc, Exception):
                raise
            self.note_failure(daemon, exc)
            return False
        self.increments.forget(daemon, gone.values())
        for k in gone:
            self.vouched.pop(k, None)
        for row in deleted:
            self.hooks.retired(row)
        for g in good:
            self.vouched[series_key(daemon, g)] = g
        if self._failing:
            self._failing = False
            self.hooks.recovered(daemon)
        return True

    def write_sync(self, daemon: str, gauges: Iterable[Gauge]) -> int:
        """The write for a thread with no event loop; -> rows written. RAISES (the caller decides how
        loud to be): a refused reading is left out and named in a ValueError after the rest landed,
        and nothing renderable at all raises before a connection is opened. No re-vouch: a sync
        writer re-writes its series on its own cadence."""
        if self._sync_unit is None:
            raise RuntimeError("GaugePublisher.write_sync needs `sync_unit=` (a sync transaction factory)")
        good, refused = split_renderable(daemon, gauges)
        if refused and not good:
            raise ValueError(f"{len(refused)} gauge(s) refused, none written: {'; '.join(refused[:3])}")
        rows, taken = self.increments.reserve(daemon, good)
        try:
            with self._sync_unit() as execute:
                store = GaugeStore(execute, self.table)
                if self._sync_timeout_s is not None:
                    store.set_local_timeouts(self._sync_timeout_s)
                n = store.upsert(daemon, rows)
        except BaseException:
            self.increments.undo(taken)
            raise
        if refused:
            raise ValueError(f"{len(refused)} gauge(s) refused, {n} written: {'; '.join(refused[:3])}")
        return n

    def note_failure(self, daemon: str, exc: Exception) -> None:
        """Report a failed write through `hooks.failed` (`first` once per streak). `write` calls it;
        so does a caller whose `write_sync` raised."""
        first = not self._failing
        self._failing = True
        self.hooks.failed(daemon, exc, first)

    def reset(self) -> None:
        """Forget everything (a fresh process)."""
        self.increments.clear()
        self.vouched.clear()
        self.last_vouch.clear()
        self._refused_seen.clear()
        self._failing = False
