"""Health probes that must never join the contention they measure (extra `[sql]`).

    arm_lock_ceiling(session, ms=250)    SET LOCAL lock_timeout for the probe's transaction
    SinkCheck(key, schema, table, ts_col) one sink: a table whose newest row is its only liveness tell
    latest_row_ages(session, checks, lookback=)  each sink's newest row and its age, ONE round trip

A PROBE THAT WAITS IS A PROBE THAT LIES. A health read queued behind a maintenance job's lock (a
compression or a vacuum holding AccessExclusive on old partitions) times out after seconds and is
then reported as "down", paging for the maintenance and not for a fault. Two rules make a probe
cheap and honest:

1. A lock ceiling, armed FIRST: the read errors fast instead of queueing into a convoy, and the
   caller maps ANY probe error to "unknown" (never down). `SET LOCAL` is transaction-scoped, not
   block-scoped: a ceiling armed inside a savepoint is reverted when that savepoint rolls back, so a
   caller that runs each probe in its own savepoint arms once at the top, outside them all. The
   ceiling then stays on the caller's transaction until it ends; give the probes their own session
   if that is not wanted.
2. Bounded reads: an unqualified `max(ts)` over a partitioned table cannot prune partitions and
   touches every one, including the cold ones maintenance holds. `latest_row_ages` bounds every
   read to `[now - lookback, now]` with BOUND parameters computed here, so the planner prunes. A
   sink with no row inside the window answers `age_s=None` (the caller decides; dead is the usual
   reading), so `lookback` must exceed every sink's down threshold and any scheduled quiet gap.

A sink is one that can fail SILENTLY: the fetch answers 200, the schedule says success, and zero
rows land (an expired credential, say). Its newest row going old is the only tell.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import identifier

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["SinkCheck", "arm_lock_ceiling", "latest_row_ages"]


async def arm_lock_ceiling(session: Any, *, ms: int = 250) -> None:
    """`SET LOCAL lock_timeout` on the session's current transaction: a probe after this raises
    (lock_not_available) instead of waiting more than `ms` milliseconds for a lock."""
    if isinstance(ms, bool) or not isinstance(ms, int) or ms <= 0:
        raise ValueError(f"arm_lock_ceiling: ms must be a positive int, got {ms!r}")
    await session.execute(text(f"SET LOCAL lock_timeout = '{ms}ms'"))


@dataclass(frozen=True)
class SinkCheck:
    """One sink. Every field is a lower-case SQL identifier, validated at construction because
    `latest_row_ages` interpolates them (the set is the caller's code, never user input, but a
    typo must not become a statement)."""

    key: str
    schema: str
    table: str
    ts_col: str

    def __post_init__(self) -> None:
        for what in ("key", "schema", "table", "ts_col"):
            identifier(getattr(self, what), f"sink {what}")


async def latest_row_ages(
    session: Any, checks: Iterable[SinkCheck], *, lookback: dt.timedelta, now: dt.datetime | None = None
) -> dict[str, dict[str, Any]]:
    """key -> {"age_s": whole seconds since the newest row inside the window (None: no row in it),
    "latest": that row's timestamp or None}, for every check, in ONE statement. Duplicate keys are
    refused (one answer would silently shadow the other). No checks: {} without a round trip."""
    checks = list(checks)
    if not checks:
        return {}
    keys = [c.key for c in checks]
    if len(set(keys)) != len(keys):
        raise ValueError(f"latest_row_ages: duplicate sink keys in {sorted(keys)}")
    if lookback <= dt.timedelta(0):
        raise ValueError(f"latest_row_ages: lookback must be positive, got {lookback}")
    hi = now if now is not None else dt.datetime.now(dt.UTC)
    if hi.tzinfo is None:
        raise TypeError("latest_row_ages: `now` must be timezone-aware")
    lo = hi - lookback
    parts = [
        f"SELECT '{c.key}' AS k, max({c.ts_col}) AS latest FROM {c.schema}.{c.table} "
        f"WHERE {c.ts_col} >= CAST(:lo AS timestamptz) AND {c.ts_col} <= CAST(:hi AS timestamptz)"
        for c in checks
    ]
    res = await session.execute(text(" UNION ALL ".join(parts)), {"lo": lo, "hi": hi})
    out: dict[str, dict[str, Any]] = {}
    for r in res:
        latest = r._mapping["latest"]
        age = None if latest is None else int((hi - latest).total_seconds())
        out[str(r._mapping["k"])] = {"age_s": age, "latest": latest}
    return out
