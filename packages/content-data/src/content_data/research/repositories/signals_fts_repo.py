"""signals-fts.db -- an FTS5 shadow of signal.db's clean rows. ALL its SQL.

signal.db belongs to a separate signal ingest (its only writer), so this side never writes it:
news (yahoo_rss) and filings (edgar_8k) rows are mirrored READ-ONLY (`mode=ro`) into this shadow by
a `fetched_at` watermark, throttled and single-flight; stocktwits noise is excluded by design. The
rerank + age decay over the candidates are the search usecase's.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

import structlog

from content_data.research.domain.text import fts_query
from content_data.research.repositories.stores import open_store

log: Any = structlog.get_logger("research.signals_fts")

#: Seconds between incremental shadow syncs.
SYNC_INTERVAL_S = 60
#: Rows per sync page.
PAGE = 5000
#: FTS candidates handed to the search rerank.
CANDIDATES = 30
MAX_DAYS = 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sig(
    event_id TEXT PRIMARY KEY, source TEXT, url TEXT, event_class TEXT,
    headline TEXT, body TEXT, tickers TEXT, item_codes TEXT,
    published_at TEXT, fetched_at TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS sig_fts USING fts5(headline, body, tickers, content=sig);
CREATE TABLE IF NOT EXISTS sig_meta(k TEXT PRIMARY KEY, v TEXT);
"""

_COLS = "s.headline, s.body, s.url, s.event_class, s.item_codes, s.published_at, s.fetched_at"


def floor_iso(days: float, now: float | None = None) -> str:
    """The `fetched_at` lower bound `days` back, in signal.db's ISO-UTC spelling."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((now or time.time()) - days * 86400))


def _prepare(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)


class SignalsFtsRepo:
    def __init__(self, shadow_path: str, source_path: str, *, sync_interval_s: float = SYNC_INTERVAL_S):
        self.path = shadow_path
        self.source = source_path
        self.sync_interval_s = sync_interval_s
        self._synced = 0.0
        self._lock = threading.Lock()

    def _conn(self) -> sqlite3.Connection:
        return open_store(self.path, 10, _prepare)

    def sync(self, force: bool = False) -> None:
        """Mirror new clean signal.db rows into the shadow. Fail-open; a sync already running or
        one inside the interval returns at once."""
        now = time.time()
        if not force and now - self._synced < self.sync_interval_s:
            return
        if not self._lock.acquire(blocking=False):
            return
        try:
            self._synced = now
            src = sqlite3.connect("file:{}?mode=ro".format(self.source.replace("\\", "/")), uri=True, timeout=5)
            try:
                with closing(self._conn()) as conn, conn:
                    while True:
                        # The watermark is (fetched_at, rowid): a fetched_at alone skipped every
                        # row sharing the timestamp a PAGE boundary fell on (a batch insert stamps
                        # many rows alike). A shadow from before the pair has rowid 0, so its first
                        # page re-reads the watermark second; INSERT OR IGNORE absorbs that.
                        meta = dict(conn.execute("SELECT k, v FROM sig_meta").fetchall())
                        wm, wm_rowid = meta.get("watermark", ""), int(meta.get("watermark_rowid") or 0)
                        rows = src.execute(
                            """SELECT event_id, source, source_url, event_class, headline,
                                      COALESCE(body,''), COALESCE(tickers,'[]'),
                                      COALESCE(item_codes,'[]'), COALESCE(published_at,''), fetched_at,
                                      rowid
                               FROM events
                               WHERE source IN ('yahoo_rss','edgar_8k')
                                 AND (fetched_at > ? OR (fetched_at = ? AND rowid > ?))
                               ORDER BY fetched_at, rowid LIMIT ?""",
                            (wm, wm, wm_rowid, PAGE),
                        ).fetchall()
                        for r in rows:
                            cur = conn.execute(
                                """INSERT OR IGNORE INTO sig(event_id, source, url, event_class, headline,
                                   body, tickers, item_codes, published_at, fetched_at)
                                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                                r[:10],
                            )
                            if cur.rowcount == 1:
                                conn.execute(
                                    "INSERT INTO sig_fts(rowid, headline, body, tickers) VALUES (?,?,?,?)",
                                    (cur.lastrowid, r[4] or "", (r[5] or "")[:4000], r[6]),
                                )
                        if rows:
                            conn.executemany(
                                "INSERT INTO sig_meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                                (("watermark", rows[-1][9]), ("watermark_rowid", str(rows[-1][10]))),
                            )
                        if len(rows) < PAGE:
                            break
            finally:
                src.close()
        except Exception as exc:
            log.warning("research_signals_sync_failed", err=repr(exc))
        finally:
            self._lock.release()

    def recent_count(self, days: float = 7) -> int | None:
        """Shadow rows fetched in the last `days` (after a sync); None when unreadable."""
        try:
            self.sync()
            with closing(self._conn()) as conn, conn:
                row = conn.execute("SELECT COUNT(*) FROM sig WHERE fetched_at >= ?", (floor_iso(days),)).fetchone()
                return int(row[0])
        except Exception:
            return None

    def candidates(
        self, query: str | None, ticker: str | None = None, event_class: str | None = None, since_days: int = 7
    ) -> list[tuple[Any, ...]]:
        """Up to CANDIDATES `(headline, body, url, event_class, item_codes, published_at,
        fetched_at)`: FTS by bm25, else (a ticker and no FTS hit) newest first. [] on failure."""
        try:
            self.sync()
            since_days = min(max(int(since_days or 7), 1), MAX_DAYS)
            cond = ["s.fetched_at >= ?"]
            params: list[Any] = [floor_iso(since_days)]
            if ticker:
                cond.append("s.tickers LIKE ?")
                params.append('%"{}"%'.format(re.sub(r"[^A-Za-z0-9.\-]", "", ticker).upper()))
            if event_class in ("news", "filing"):
                cond.append("s.event_class = ?")
                params.append(event_class)
            where = " AND ".join(cond)  # fixed fragments above; every value is a bind
            q = fts_query(query)
            rows: list[tuple[Any, ...]] = []
            with closing(self._conn()) as conn, conn:
                if q:
                    rows = conn.execute(
                        f"SELECT {_COLS} FROM sig_fts f JOIN sig s ON s.rowid = f.rowid "
                        f"WHERE sig_fts = ? AND {where} ORDER BY bm25(sig_fts) LIMIT ?",
                        [q, *params, CANDIDATES],
                    ).fetchall()
                if not rows and ticker:  # ticker-only fallback: newest first
                    rows = conn.execute(
                        f"SELECT {_COLS} FROM sig s WHERE {where} ORDER BY s.fetched_at DESC LIMIT ?",
                        [*params, CANDIDATES],
                    ).fetchall()
            return rows
        except Exception as exc:
            log.warning("research_signals_search_failed", err=repr(exc))
            return []
