"""The column watch: a column that has never been non-NULL is a producer nobody wrote.

A value column with at least `min_rows` rows in the window and ZERO non-NULL values among them is
a finding. A sparse column (5% filled) is a design choice; an EMPTY one is a missing producer that
every reader treats as a quiet input. The rule is deliberately that narrow.

    ColumnWatch     the host's declarations, as data: the watched tables, the allow list, the
                    declared producers, what a producer cannot write, the closed eras, the wording
    run(...)        one run -> a `watch.spec.Probe` (DOWN / INSUFFICIENT / OK) with its evidence
    Io              the reads a run makes, as plain callables (a host binds and patches its own)
    verdict(...)    the pure status ladder over a `Findings`; `Wording` holds its sentences
    judge_partitions, watch_closures, partition_key
                    the per-producer pass and the closed-era watch
    never_nonnull, classify_suppressions
                    the pure rule and the expiry classifier every declaration goes through
    ScopeRules, classify_scope
                    what the watch is NOT looking at: every table with rows is watched, excused,
                    backlogged or UNDECIDED; `reads.scope_probe` is the live `Io.scope`

The SQL `Io` is `platform_kit.sqlkit.column_watch.reads.Reads` (`[sql]`); this package's core
is the standard library. Every table name, column name, window, floor and sentence is the
caller's: the package names no schema.
"""

from __future__ import annotations

from platform_kit.sqlkit.column_watch.probe import ColumnsFn, ColumnWatch, Io, ScopeFn, VisibleFn, run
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
    partition_key,
    unwritten_by_every_live_producer,
    watch_closures,
)
from platform_kit.sqlkit.column_watch.scope import ScopeRules, classify_scope, unreadable
from platform_kit.sqlkit.column_watch.verdict import (
    DEFAULT_ALSO,
    ROWS,
    Findings,
    Window,
    Wording,
    classify_suppressions,
    never_nonnull,
    verdict,
)

__all__ = [
    "DEFAULT_ALSO",
    "ROWS",
    "Closure",
    "ColumnWatch",
    "ColumnsFn",
    "CountsFn",
    "Findings",
    "Io",
    "NotWritten",
    "Partition",
    "PartitionJob",
    "PartitionResult",
    "ReopenedFn",
    "ScopeFn",
    "ScopeRules",
    "UndeclaredFn",
    "VisibleFn",
    "Window",
    "Wording",
    "classify_scope",
    "classify_suppressions",
    "judge_partitions",
    "never_nonnull",
    "not_written_keys",
    "partition_key",
    "run",
    "unreadable",
    "unwritten_by_every_live_producer",
    "verdict",
    "watch_closures",
]
