"""One research mirror cycle: every spec, SQLite -> Postgres, each table its own transaction.

One bad table must not stop the rest, and its failure has to be VISIBLE in the mirror itself
(`research.sync_state.last_error`): a reader checking freshness would otherwise see a stale
watermark with no explanation. A failure to even RECORD that failure is re-raised, so the cycle
is not clean and the daemon withholds its beat (the outside watcher then pages).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import structlog
from psycopg import Connection

from content_data.observe import degraded
from content_data.research.domain.mirror_specs import SPECS, MirrorSpec
from content_data.research.repositories import mirror_repo, mirror_source_repo

log: Any = structlog.get_logger("research_mirror")


@dataclass
class CycleResult:
    rows: int = 0
    copied: dict[str, int] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)


def sync_table(conn: Connection[Any], spec: MirrorSpec, data_dir: str, batch: int) -> tuple[int, str | None]:
    """Copy one spec's delta (or, in full mode, its whole table) and return (rows, new watermark).
    Does not commit.

    A MISSING SQLite file raises: every store in SPECS exists beside a running research service, so
    a missing one is a moved or broken data mount. Returning (0, wm) here once read as a clean cycle
    -- sync_state fresh, last_error cleared, the caller's liveness beat firing -- while the mirror
    stopped. Raising lands it in last_error and fails the cycle instead; the mirror keeps its rows."""
    with conn.cursor() as cur:
        wm = mirror_repo.watermark(cur, spec.target)
    path = mirror_source_repo.source_path(data_dir, spec)
    if not path.exists():
        raise FileNotFoundError(f"research store missing: {path}")
    rows = mirror_source_repo.read_rows(path, spec, wm, batch)
    # An empty read returns BEFORE the reconcile: that early return is the fail-safe that keeps a
    # missing/locked/unmounted file from reading as "the corpus is empty" and wiping the mirror.
    if not rows:
        return 0, wm
    payload = spec.payload(rows)
    with conn.cursor() as cur:
        mirror_repo.upsert(cur, spec, payload)
        if spec.mode == "full":
            gone = mirror_repo.reconcile(cur, spec, spec.keep_ids(payload))
            if gone:
                log.info("research_mirror_reconciled", table=spec.target, deleted=gone)
    return len(payload), spec.advance(rows, wm)


def run_once(conn: Connection[Any], data_dir: str, batch: int, specs: Sequence[MirrorSpec] = SPECS) -> CycleResult:
    """Every spec once. A table that raises is rolled back, recorded in sync_state.last_error and
    skipped; the cycle carries on."""
    out = CycleResult()
    for spec in specs:
        try:
            n, wm = sync_table(conn, spec, data_dir, batch)
            with conn.cursor() as cur:
                mirror_repo.record_ok(cur, spec.target, wm, n)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            log.warning("research_mirror_table_failed", table=spec.target, err=repr(exc))
            with conn.cursor() as cur:
                mirror_repo.record_error(cur, spec.target, exc)
            conn.commit()
            out.failed[spec.target] = repr(exc)
            degraded(f"research_mirror: {spec.target} failed: {str(exc)[:120]}")
            continue
        out.rows += n
        if n:
            out.copied[spec.target] = n
    log.info("research_mirror_cycle", rows=out.rows, copied=out.copied, failed=sorted(out.failed))
    return out
