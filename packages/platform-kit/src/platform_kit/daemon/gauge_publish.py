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

The process-side residue, held here so no consumer re-writes it:

  `publish(daemon, gauges)`  write from wherever the caller is (a heartbeat hook does not know if it
                             runs on an event loop or a sync streamer thread); never raises
  `read_render(...)`         every row through `render_rows`, BLIND IS NOT ZERO: a read that fails or
                             does not finish inside `timeout_s` renders the live rows alone and counts
                             ONE error, so an unreadable table never renders as "nothing to report"
  `prune(older_than_s)`      the janitor: rows no live process vouched for, plus rows the exposition
                             cannot render, in one transaction; None when it could not run, never 0

The transaction is the caller's: `unit()` opens one and yields an `AsyncTxn` (execute + commit);
`sync_unit()` is a context manager yielding an `Execute` that commits on a clean exit. Standard
library only; `platform_kit.daemon.gauge_session` adapts an async SQLAlchemy session.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from platform_kit.daemon.gauge_store import AsyncGaugeStore, GaugeStore
from platform_kit.daemon.gauges import (
    AgeSeries,
    Gauge,
    Increments,
    SeriesKey,
    render_rows,
    series_key,
    split_renderable,
)
from platform_kit.sqlkit import qualified

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterable, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager, AbstractContextManager

    from platform_kit.daemon.gauge_store import Execute

__all__ = ["VOUCH_S", "AsyncTxn", "GaugePublisher", "PruneResult", "PublishHooks"]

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
    unreadable(exc)                `read_render` could not read the table (it renders the live rows alone)
    prune_failed(exc)              `prune` could not run (it returns None)
    """

    refused: Callable[[str, str, bool], None] = _nothing
    failed: Callable[[str, Exception, bool], None] = _nothing
    recovered: Callable[[str], None] = _nothing
    retired: Callable[[dict[str, Any]], None] = _nothing
    unreadable: Callable[[Exception], None] = _nothing
    prune_failed: Callable[[Exception], None] = _nothing


@dataclass(frozen=True)
class PruneResult:
    """What one `prune` deleted: rows aged past the window, and rows the exposition cannot render."""

    aged: list[dict[str, Any]]
    unrenderable: list[dict[str, Any]]

    @property
    def count(self) -> int:
        return len(self.aged) + len(self.unrenderable)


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
        #: `publish`'s scheduled writes, held until done (a bare task can be collected mid-flight)
        self.pending: set[asyncio.Task[bool]] = set()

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

    # -- from any thread -----------------------------------------------------------------------------
    def publish(self, daemon: str, gauges: Iterable[Gauge]) -> None:
        """Write from wherever the caller is; never raises. Inside a running event loop the async
        `write` is scheduled on it (held in `pending` until done); on a thread with no loop
        `write_sync` runs here, a raise reported through `hooks.failed` and the first landed write
        after a streak through `hooks.recovered`."""
        rows = list(gauges)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            task = loop.create_task(self.write(daemon, rows))
            self.pending.add(task)
            task.add_done_callback(self.pending.discard)
            return
        try:
            self.write_sync(daemon, rows)
        except Exception as exc:  # never raises: reported, not thrown
            self.note_failure(daemon, exc)
            return
        if self._failing:
            self._failing = False
            self.hooks.recovered(daemon)

    # -- the read and the janitor -------------------------------------------------------------------
    def _need_unit(self, what: str) -> Callable[[], AbstractAsyncContextManager[AsyncTxn]]:
        if self._unit is None:
            raise RuntimeError(f"GaugePublisher.{what} needs `unit=` (an async transaction factory)")
        return self._unit

    async def read_render(
        self,
        *,
        now: dt.datetime | None = None,
        live: Iterable[Mapping[str, Any]] = (),
        age: AgeSeries | None = None,
        on_error: Callable[[Mapping[str, Any], Exception], None] | None = None,
        timeout_s: float | None = None,
    ) -> tuple[list[str], int]:
        """-> (exposition lines, errors): every row plus `live` through `render_rows`. A read that
        fails or does not finish inside `timeout_s` renders `live` alone, counts ONE error and is
        reported through `hooks.unreadable`."""
        live = list(live)
        try:
            unit = self._need_unit("read_render")
            async with asyncio.timeout(timeout_s), unit() as txn:
                rows = await AsyncGaugeStore(txn.execute, self.table).read_all()
        except Exception as exc:  # TimeoutError too: a read that did not finish failed
            self.hooks.unreadable(exc)
            lines, errors = render_rows([], now=now, live=live, age=age, on_error=on_error)
            return lines, errors + 1
        return render_rows(rows, now=now, live=live, age=age, on_error=on_error)

    async def prune(self, older_than_s: float, *, now: dt.datetime | None = None) -> PruneResult | None:
        """Delete every row no live process vouched for in `older_than_s` seconds, and every row the
        exposition cannot render (any age: some writer got past the refusal), in one transaction.
        None when it could not run (reported through `hooks.prune_failed`): "did not look" is never 0."""
        if older_than_s <= 0:
            raise ValueError(f"prune: older_than_s must be positive, got {older_than_s}")
        try:
            async with self._need_unit("prune")() as txn:
                store = AsyncGaugeStore(txn.execute, self.table)
                aged = await store.prune_older_than(older_than_s, now)
                bad = await store.prune_unrenderable()
                await txn.commit()
        except Exception as exc:  # never raises: reported, not thrown
            self.hooks.prune_failed(exc)
            return None
        return PruneResult(aged, bad)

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
