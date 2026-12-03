"""The PER-PRODUCER pass: the never-non-NULL question asked once per declared producer.

The table-wide question cannot see a column one producer always fills and another never writes.
So a table may declare a producer column and its values (`ColumnWatch.partition`), and each
declared, not-closed producer is judged on its own -- a strict SUPERSET of the table-wide rule: a
column already dead table-wide is not re-reported per producer, so no finding is lost or doubled.

Two structural declarations are expressed here, and each expires into a finding:

* a column a producer does not write BY CONSTRUCTION (`ColumnWatch.not_written`) is `excluded`,
  not dead -- and CONTRADICTED the day that producer writes it;
* a producer whose era is CLOSED (`Closure`) is never judged in the window; it is asked one EXISTS
  instead: has anything written it after the era's declared last day?

The reads are INJECTED (`counts`, `has_undeclared`, `reopened`), so a caller's own bindings are
the ones its tests patch; `column_watch.reads.Reads` is the SQL implementation.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from platform_kit.sqlkit.column_watch.verdict import ROWS, never_nonnull

#: one read of a table's (or one producer's) window: (session, table, tcol, cols, *, part=None)
CountsFn = Callable[..., Awaitable[dict[str, int]]]
#: (session, table, pcol, tcol, declared) -> does the window carry a producer value nobody declared?
UndeclaredFn = Callable[[Any, str, str, str, tuple[str, ...]], Awaitable[bool]]
#: (session, table, tcol, closure) -> has a CLOSED producer written a row after its last day?
ReopenedFn = Callable[[Any, str, str, "Closure"], Awaitable[bool]]

#: the producer column -> its declared values, per table
Partition = Mapping[str, tuple[str, tuple[str, ...]]]
#: table -> producer value -> {column: the reason it cannot write it}
NotWritten = Mapping[str, Mapping[str, Mapping[str, str]]]


@dataclass(frozen=True)
class Closure:
    """A producer whose forward lane is RETIRED: its rows are history and nothing writes it.

    Attributes:
        column: the producer column (the table's `partition` column).
        value: the producer value.
        last_day: the last day of the era; a row stamped after its END is a finding.
        reason: why it closed, with a pointer -- a closure is a decision.
    """

    column: str
    value: str
    last_day: dt.date
    reason: str


def partition_key(table: str, col: str, pcol: str, pval: object) -> str:
    """The finding / declaration key of a per-producer result, built in exactly one place.

    Args:
        table: `schema.table`.
        col: the column, or `*` for the producer as a whole.
        pcol: the producer column.
        pval: the producer value; None reads `(null)`.

    Returns:
        `schema.table.col@pcol=value`.
    """
    return f"{table}.{col}@{pcol}={'(null)' if pval is None else pval}"


@dataclass(frozen=True)
class PartitionJob:
    """One partitioned table's per-producer pass: what to ask, and what is already decided.

    Attributes:
        table: `schema.table`.
        tcol: the window timestamp column.
        cols: the value columns (the window column may be among them; it is never judged).
        pcol: the producer column.
        declared: every declared producer, closed ones included.
        closed: the declared producers whose era is CLOSED: never judged in the window.
        table_dead: the table-wide finding, which suppresses per-producer duplicates.
        omits: producer -> {column: reason} it cannot write by construction.
    """

    table: str
    tcol: str
    cols: Sequence[str]
    pcol: str
    declared: tuple[str, ...]
    closed: frozenset[str]
    table_dead: Sequence[str]
    omits: Mapping[str, Mapping[str, str]]


@dataclass
class PartitionResult:
    """One table's per-producer findings -- or, through `absorb`, every table's.

    Attributes:
        dead: per-producer dead columns, not suppressed.
        allowed: per-producer dead columns an allow-list entry suppressed.
        excluded: dead BY CONSTRUCTION: the not-written declaration holds.
        thin: producers under the floor but above zero rows.
        unseen: declared producers with zero rows in the window.
        undeclared: `table[pcol]`, at most one per table.
        judged: the keys this run EVALUATED.
        declared: the keys it COULD have evaluated.
    """

    dead: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    thin: list[str] = field(default_factory=list)
    unseen: list[str] = field(default_factory=list)
    undeclared: list[str] = field(default_factory=list)
    judged: set[str] = field(default_factory=set)
    declared: set[str] = field(default_factory=set)

    def absorb(self, other: PartitionResult) -> None:
        """Fold another table's result into this one."""
        self.dead.extend(other.dead)
        self.allowed.extend(other.allowed)
        self.excluded.extend(other.excluded)
        self.thin.extend(other.thin)
        self.unseen.extend(other.unseen)
        self.undeclared.extend(other.undeclared)
        self.judged |= other.judged
        self.declared |= other.declared


async def judge_partitions(
    session: Any,
    job: PartitionJob,
    *,
    counts: CountsFn,
    has_undeclared: UndeclaredFn,
    allow: Mapping[str, str],
    min_rows: int,
) -> PartitionResult:
    """Ask the never-non-NULL question once per DECLARED, NOT-CLOSED producer.

    Zero rows is `unseen` (a producer this mechanism cannot reach), a handful is `thin`. A column
    in the producer's `omits` that reads never-non-NULL is `excluded` -- checked BEFORE the
    table-wide suppressor, so a declaration is never read as cleared just because the whole table
    is dead. A column dead table-wide is not reported again, but an allow-list entry covering it is
    still a suppression DOING WORK and is kept in `allowed`.

    Args:
        session: passed through to the reads.
        job: the table, its producers and what is already decided.
        counts: the presence read, called with `part=(pcol, value)`.
        has_undeclared: the undeclared-producer read.
        allow: the allow list (finding key -> reason).
        min_rows: the per-producer row floor.

    Returns:
        The table's per-producer result.
    """
    values = [c for c in job.cols if c != job.tcol]
    live = [pv for pv in job.declared if pv not in job.closed]
    out = PartitionResult(declared={partition_key(job.table, c, job.pcol, pv) for c in values for pv in live})
    for pval in live:
        pc = await counts(session, job.table, job.tcol, job.cols, part=(job.pcol, pval))
        n = pc.get(ROWS, 0)
        if n < min_rows:
            (out.unseen if n == 0 else out.thin).append(partition_key(job.table, "*", job.pcol, pval))
            continue
        out.judged |= {partition_key(job.table, c, job.pcol, pval) for c in values}
        omitted = job.omits.get(pval, {})
        for c in never_nonnull(pc, job.tcol, min_rows):
            key = partition_key(job.table, c, job.pcol, pval)
            if c in omitted:
                out.excluded.append(key)
            elif c in job.table_dead:
                if key in allow:
                    out.allowed.append(key)
            else:
                (out.dead if key not in allow else out.allowed).append(key)
    # closed values stay in the declared set: their rows are reported by the closure watch, not as
    # an undeclared provenance
    if await has_undeclared(session, job.table, job.pcol, job.tcol, job.declared):
        out.undeclared.append(f"{job.table}[{job.pcol}]")
    return out


def unwritten_by_every_live_producer(
    table: str, col: str, partition: Partition, closed: frozenset[str], not_written: NotWritten
) -> bool:
    """Does EVERY declared, not-closed producer of `table` declare `col` not written?

    Then a table-wide never-non-NULL on it is the declarations' fact, not a finding. One producer
    without the declaration -- or an unpartitioned table, or no live producer -- keeps the
    table-wide finding, so a declaration on one lane can never soak up another lane's death.

    Args:
        table: `schema.table`.
        col: the column.
        partition: the producer declarations.
        closed: the table's closed producer values.
        not_written: the not-written declarations.

    Returns:
        True only when every live producer declares it.
    """
    part = partition.get(table)
    if part is None:
        return False
    live = [pv for pv in part[1] if pv not in closed]
    by_p = not_written.get(table, {})
    return bool(live) and all(col in by_p.get(pv, {}) for pv in live)


def not_written_keys(not_written: NotWritten, partition: Partition) -> list[str]:
    """Every not-written declaration as a partition key, for `classify_suppressions`.

    A table with no producer declaration gets the producer column `?`, which no pass can ever
    evaluate -- so the classifier calls it PHANTOM the day that table is judged.

    Args:
        not_written: the not-written declarations.
        partition: the producer declarations.

    Returns:
        The keys, sorted.
    """
    return sorted(
        partition_key(t, c, partition[t][0] if t in partition else "?", p)
        for t, by_p in not_written.items()
        for p, cols in by_p.items()
        for c in cols
    )


async def watch_closures(
    session: Any, table: str, tcol: str, closures: Sequence[Closure], *, reopened: ReopenedFn
) -> dict[str, dict[str, Any]]:
    """`{partition key: {last_day, reason, reopened}}` for every CLOSED era on this table.

    Published whole, not just the hits: a closure is a decision, and the metrics must say what
    the probe decided NOT to judge and why.

    Args:
        session: passed through to `reopened`.
        table: `schema.table`.
        tcol: the window timestamp column.
        closures: the table's closed eras.
        reopened: the read that asks whether one carries rows after its end.

    Returns:
        One entry per closure.
    """
    out: dict[str, dict[str, Any]] = {}
    for cl in closures:
        out[partition_key(table, "*", cl.column, cl.value)] = {
            "last_day": cl.last_day.isoformat(),
            "reason": cl.reason,
            "reopened": await reopened(session, table, tcol, cl),
        }
    return out
