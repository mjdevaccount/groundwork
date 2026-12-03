"""The GATHERING half: one run over every watched table, handed to `verdict`.

For each watched table: its value columns (an empty answer is split into ABSENT -- the table does
not exist, a defect -- and UNREADABLE -- it exists and this role sees no value column, a guard that
could not look); its closed eras (watched BEFORE the floor, because a reopened lane may be the only
thing in the window); the row floor; then which columns never carried a value, minus the allow
list, minus what every live producer declares it cannot write. A partitioned table is then asked
again per producer (`producers.judge_partitions`). Last, the declarations are classified against
what this run actually judged, so an entry that outlived its condition is a finding, and a thin
table is never evidence that one cleared.

The reads are an `Io`: plain callables, so a host binds its own (and its tests patch them).
`column_watch.reads.Reads.io()` builds the SQL one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit import qualified
from platform_kit.sqlkit.column_watch.producers import (
    Closure,
    CountsFn,
    NotWritten,
    Partition,
    PartitionJob,
    PartitionResult,
    ReopenedFn,
    UndeclaredFn,
    judge_partitions,
    not_written_keys,
    unwritten_by_every_live_producer,
    watch_closures,
)
from platform_kit.sqlkit.column_watch.verdict import (
    ROWS,
    Findings,
    Window,
    Wording,
    classify_suppressions,
    never_nonnull,
    verdict,
)

if TYPE_CHECKING:
    from platform_kit.watch.spec import Probe

#: (session, table) -> the table's value columns, in ordinal order
ColumnsFn = Callable[[Any, str], Awaitable[list[str]]]
#: (session, table) -> does the table exist and is it visible to this role?
VisibleFn = Callable[[Any, str], Awaitable[bool]]
#: (session, watched tables) -> the scope verdict: `stale_backlog`, `undecided`, `n_backlog`
ScopeFn = Callable[[Any, set[str]], Awaitable[Mapping[str, Any]]]


@dataclass(frozen=True)
class Io:
    """The reads one run makes; each is called exactly as its alias documents.

    Attributes:
        columns: a table's value columns.
        table_visible: whether a table exists and this role sees it.
        counts: the presence read (table-wide without `part`, per producer with it).
        has_undeclared: whether a window carries an undeclared producer value.
        closed_reopened: whether a closed era carries rows after its end.
        scope: the scope reader, or None when the caller audits no scope.
    """

    columns: ColumnsFn
    table_visible: VisibleFn
    counts: CountsFn
    has_undeclared: UndeclaredFn
    closed_reopened: ReopenedFn
    scope: ScopeFn | None = None


@dataclass(frozen=True, eq=False)
class ColumnWatch:
    """What to watch and what has been decided about it -- the host's declarations, as data.

    Five kinds of decision, and each EXPIRES into a finding, because an ack that never expires
    suppresses nothing and hides everything: a watched table that disappears reads ABSENT; an
    `allow` entry whose column carries values reads STALE; a `partition` value nobody declared in
    the window reads UNDECLARED; a `not_written` column the producer now writes reads CONTRADICTED;
    a `closed` era with a row after its end reads REOPENED.

    Attributes:
        watched: `schema.table` -> its window timestamp column.
        window: the window and the row floor.
        allow: finding key -> why that column is NULL for now.
        partition: table -> (producer column, declared producer values).
        not_written: table -> producer -> {column: why it cannot write it}.
        closed: table -> its closed producer eras.
        wording: the rung sentences.

    Every watched table must be a lower-case `schema.table` (`sqlkit.qualified`): the SQL reads
    interpolate it, so a name that cannot be read is refused HERE, at configuration, rather than
    halfway through a run. Compared and hashed by identity (`eq=False`): it holds mappings.
    """

    watched: Mapping[str, str]
    window: Window
    allow: Mapping[str, str] = field(default_factory=dict)
    partition: Partition = field(default_factory=dict)
    not_written: NotWritten = field(default_factory=dict)
    closed: Mapping[str, tuple[Closure, ...]] = field(default_factory=dict)
    wording: Wording = field(default_factory=Wording)

    def __post_init__(self) -> None:
        for table in self.watched:
            qualified(table, "watched table")


@dataclass
class _Run:
    """One run's accumulators."""

    watch: ColumnWatch
    io: Io
    dead: list[str] = field(default_factory=list)
    thin: list[str] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    rows_seen: dict[str, int] = field(default_factory=dict)
    judged: dict[str, set[str]] = field(default_factory=dict)
    parts: PartitionResult = field(default_factory=PartitionResult)
    closed_meta: dict[str, dict[str, Any]] = field(default_factory=dict)

    async def table(self, session: Any, table: str, tcol: str) -> None:
        w, io = self.watch, self.io
        cols = await io.columns(session, table)
        if not cols:
            (self.unreadable if await io.table_visible(session, table) else self.absent).append(table)
            return
        if tcol not in cols:
            cols = [*cols, tcol]
        closures = w.closed.get(table, ())
        self.closed_meta |= await watch_closures(session, table, tcol, closures, reopened=io.closed_reopened)
        counts = await io.counts(session, table, tcol, cols)
        self.rows_seen[table] = counts.get(ROWS, 0)
        if counts.get(ROWS, 0) < w.window.min_rows:
            self.thin.append(table)
            return
        self.judged[table] = {c for c in cols if c != tcol}
        table_dead = never_nonnull(counts, tcol, w.window.min_rows)
        shut = frozenset(cl.value for cl in closures)
        for c in table_dead:
            key = f"{table}.{c}"
            if key in w.allow:
                self.allowed.append(key)
            elif not unwritten_by_every_live_producer(table, c, w.partition, shut, w.not_written):
                self.dead.append(key)
        if (part := w.partition.get(table)) is not None:
            pcol, declared = part
            closed = frozenset(cl.value for cl in closures if cl.column == pcol)
            omits = w.not_written.get(table, {})
            await self._producers(session, PartitionJob(table, tcol, cols, pcol, declared, closed, table_dead, omits))

    async def _producers(self, session: Any, job: PartitionJob) -> None:
        """The same question once per declared producer: a strict superset of the table-wide pass."""
        w, io = self.watch, self.io
        self.parts.absorb(
            await judge_partitions(
                session,
                job,
                counts=io.counts,
                has_undeclared=io.has_undeclared,
                allow=w.allow,
                min_rows=w.window.min_rows,
            )
        )

    def metrics(self, scope: Mapping[str, Any] | None) -> tuple[dict[str, Any], Findings]:
        w, parts = self.watch, self.parts
        dead, allowed = self.dead + parts.dead, self.allowed + parts.allowed
        suppressions = classify_suppressions(list(w.allow), self.judged, allowed, parts.judged, parts.declared)
        # the same classifier, the other way up: a "stale" not-written key is a column the
        # producer was declared unable to write and now DOES
        exclusions = classify_suppressions(
            not_written_keys(w.not_written, w.partition), self.judged, parts.excluded, parts.judged, parts.declared
        )
        reopened = sorted(k for k, m in self.closed_meta.items() if m["reopened"])
        metrics: dict[str, Any] = {
            "window_days": w.window.days,
            # capped at the floor by the presence read: not a table size
            "rows_upto_floor": self.rows_seen,
            "never_nonnull": dead,
            "thin": self.thin,
            "absent": self.absent,
            "unreadable": self.unreadable,
            "n_watched": len(w.watched),
            "scope": sorted(w.watched),
            "allowed": sorted(allowed),
            "n_allowed": len(allowed),
            "suppressions": suppressions,
            "partitioned": {
                t: {"column": c, "declared": list(v), "closed": sorted(cl.value for cl in w.closed.get(t, ()))}
                for t, (c, v) in w.partition.items()
                if t in w.watched
            },
            "excluded": sorted(parts.excluded),
            "exclusions": exclusions,
            "closed_partitions": self.closed_meta,
            "reopened_partitions": reopened,
            "scope_coverage": scope,
            "thin_partitions": sorted(parts.thin),
            "unseen_partitions": sorted(parts.unseen),
            "undeclared_partitions": sorted(parts.undeclared),
        }
        found = Findings(
            watched=w.watched,
            dead=dead,
            absent=self.absent,
            unreadable=self.unreadable,
            undeclared=parts.undeclared,
            unseen=parts.unseen,
            thin=self.thin,
            thin_parts=parts.thin,
            allowed=allowed,
            stale_allow=suppressions["stale"] + suppressions["phantom"],
            reopened=reopened,
            contradicted=exclusions["stale"] + exclusions["phantom"],
            scope=scope,
        )
        return metrics, found


async def run(session: Any, watch: ColumnWatch, io: Io) -> Probe:
    """One column-watch run: gather every watched table, then judge.

    A table that does not exist never takes the others with it: an empty column list is classified
    (absent or unreadable) before any read interpolates its name, and a name no read could
    interpolate was refused when the `ColumnWatch` was built.

    Args:
        session: passed to every read.
        watch: what to watch and what has been decided.
        io: the reads.

    Returns:
        The verdict, with the evidence as its metrics (`n_allowed`, `suppressions`,
        `exclusions`, `closed_partitions`, `scope_coverage` and the rest: a suppression nobody
        can count is the shape of every defect this probe exists to catch).
    """
    acc = _Run(watch, io)
    for table, tcol in watch.watched.items():
        await acc.table(session, table, tcol)
    scope = await io.scope(session, set(watch.watched)) if io.scope is not None else None
    metrics, found = acc.metrics(scope)
    return verdict(metrics, found, window=watch.window, wording=watch.wording)
