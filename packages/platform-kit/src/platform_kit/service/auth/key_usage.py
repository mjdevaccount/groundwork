"""The durable key-usage ledger and the fold that feeds it (extra `[sql]`).

`authenticators.KeyUsage` records, in process, when each API-key fingerprint was last presented and
how often. A database write per request would put the database on the authentication path (a slow
database would start refusing valid credentials), so the hot path stays a dict write and
`flush_once` folds the accumulated view into the consumer's table on the consumer's cadence.

THE TABLE IS THE CONSUMER'S (validated name, `ddl(table)` for its shape). The retirement decision
for a key is made on `last_seen_at`, which is why the merge uses GREATEST: two processes (a
blue/green pair) each hold their own view, and whichever writes second must not move `last_seen_at`
BACKWARDS and make a live key look cold.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified

if TYPE_CHECKING:
    from collections.abc import Callable

    from .authenticators import KeyUsage


def ddl(table: str) -> str:
    """CREATE TABLE IF NOT EXISTS for the ledger this store reads and writes."""
    t = qualified(table, "key usage table")
    return f"""
        CREATE TABLE IF NOT EXISTS {t} (
            fingerprint text PRIMARY KEY, first_seen_at timestamptz NOT NULL DEFAULT now(),
            last_seen_at timestamptz NOT NULL DEFAULT now(), hits bigint NOT NULL DEFAULT 0);
    """


class KeyUsageStore:
    """Two statements: fold a snapshot in, read the ledger back."""

    def __init__(self, session: Any, table: str) -> None:
        self._session = session
        self.table: str = qualified(table, "key usage table")

    async def merge(self, seen: dict[str, dt.datetime], hits: dict[str, int]) -> int:
        """Fold one process's observations in; returns rows touched (an upsert touches every row it
        is handed). `hits` is the delta since the last fold, so it accumulates; `first_seen_at` is
        never updated."""
        if not seen:
            return 0
        t = self.table
        rows = [{"fp": fp, "ts": ts, "n": int(hits.get(fp, 0))} for fp, ts in seen.items()]
        await self._session.execute(
            text(f"""
            INSERT INTO {t} (fingerprint, first_seen_at, last_seen_at, hits)
            VALUES (:fp, :ts, :ts, :n)
            ON CONFLICT (fingerprint) DO UPDATE
               SET last_seen_at = GREATEST({t}.last_seen_at, EXCLUDED.last_seen_at),
                   hits         = {t}.hits + EXCLUDED.hits
            """),
            rows,
        )
        return len(rows)

    async def all(self) -> list[dict[str, Any]]:
        """The whole ledger, most recently seen first, with `idle_seconds` computed by the database
        clock so every reader gets the same number. Small by construction: one row per key ever
        used."""
        res = await self._session.execute(
            text(f"""
            SELECT fingerprint, first_seen_at, last_seen_at, hits,
                   EXTRACT(EPOCH FROM (now() - last_seen_at))::bigint AS idle_seconds
              FROM {self.table}
             ORDER BY last_seen_at DESC
            """)
        )
        return [dict(r) for r in res.mappings().all()]


async def flush_once(usage: KeyUsage, session_maker: Callable[[], Any], table: str) -> int:
    """One fold of `usage` into `table`, committed. Returns rows touched; 0 when nothing was seen.

    Raises what the database raises: the caller's cadence loop decides how a failed fold is logged
    and counted (it must never be silent: a ledger believed to be recording that has not written
    for a day makes every key look cold)."""
    seen_ts = usage.seen_at()
    if not seen_ts:
        return 0
    hits = usage.drain_hits()
    seen = {fp: dt.datetime.fromtimestamp(ts, tz=dt.UTC) for fp, ts in seen_ts.items()}
    async with session_maker() as session:
        n = await KeyUsageStore(session, table).merge(seen, hits)
        await session.commit()
    return n
