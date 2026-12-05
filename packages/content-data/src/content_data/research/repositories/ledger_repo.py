"""ledger.db -- every metered call that LEAVES the host (search, fetch, quote, evidence), and its
Prometheus view. ALL of its SQL lives here.

The QUERY IS NOT STORED, only a hash of it. Volume, provider mix, latency and error rate are what a
ledger is for; the text of every question ever asked is a different and much larger promise, and a
store that quietly becomes a search history is not one anybody consented to.

A mirror may copy `search_calls` elsewhere by watermark (the durable history), so the local
retention prune loses nothing there. Pruning makes the /metrics "lifetime" counters WINDOWED:
totals can step DOWN when old rows age out, which Prometheus reads as a counter reset --
rate()/increase() handle that by design.

Watch it from outside the process: `research_ledger_up 0` means unreadable, an absent series means
nobody is scraping, and `research_ledger_newest_call_timestamp_seconds` falling behind now means
it stopped advancing.
"""

from __future__ import annotations

import hashlib
import threading
import time
import urllib.parse
from contextlib import closing
from typing import Any

import structlog

from content_data.research.repositories.stores import LazySchemaStore

log: Any = structlog.get_logger("research.ledger")

#: 180 days at ~350 rows/day bounds the /metrics full scan at ~60k rows (as-built audit 2026-08-03:
#: nothing ever deleted rows and /metrics scans every 30 s). No deployment ever tuned it, so a constant.
RETENTION_DAYS = 180
#: Writes between prune passes -- a cheap DELETE against the ts index.
PRUNE_EVERY = 1024

_SCHEMA = """
CREATE TABLE IF NOT EXISTS search_calls (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    caller     TEXT,
    kind       TEXT NOT NULL,   -- search | fetch | quote | evidence
    lane       TEXT,            -- search category, the fetch tier, or the refusal rule
    provider   TEXT NOT NULL,   -- searxng | crawl4ai | urllib | yahoo | cache | refused
    query_hash TEXT,            -- sha256[:16] of the query; NEVER the query
    url_host   TEXT,
    n_results  INTEGER,
    engines    TEXT,
    latency_ms INTEGER,
    bytes      INTEGER,
    cache_hit  INTEGER NOT NULL DEFAULT 0,
    error      TEXT
);
CREATE INDEX IF NOT EXISTS search_calls_ts ON search_calls(ts);
"""

_FAMILIES = (
    ("research_calls_total", "counter", "external calls recorded, by kind and provider", 2),
    ("research_call_errors_total", "counter", "recorded calls that failed", 3),
    ("research_cache_hits_total", "counter", "calls served from cache — no packet left the host", 4),
    ("research_response_bytes_total", "counter", "bytes returned by external calls", 5),
    ("research_results_total", "counter", "search results returned", 6),
    ("research_latency_ms_sum", "counter", "summed call latency; divide by _count for a mean", 7),
    ("research_latency_ms_count", "counter", "calls that recorded a latency", 8),
)


def _esc(v: object) -> str:
    """Prometheus label-value escaping: one unescaped quote and the parser drops the LINE."""
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _query_hash(query: str | None) -> str | None:
    """A privacy hash, never the text. Continuity-frozen: it must equal the live ledger.db rows."""
    if not query:
        return None
    return hashlib.sha256(query.encode("utf-8", "replace")).hexdigest()[:16]


class LedgerRepo(LazySchemaStore):
    """The search ledger at `path`. FAIL-OPEN in every direction: a ledger that is down must never
    take a search with it, and a write must never fail the call it describes."""

    SCHEMA = _SCHEMA
    OPEN_EVENT = "research_ledger_open_failed"

    def __init__(self, path: str, *, retention_days: int = RETENTION_DAYS, prune_every: int = PRUNE_EVERY):
        super().__init__(path)
        self.retention_days = retention_days
        self.prune_every = prune_every
        self._writes = 0
        self._lock = threading.Lock()

    def write(
        self,
        kind: str,
        provider: str,
        *,
        caller: str | None = None,
        lane: str | None = None,
        query: str | None = None,
        url: str | None = None,
        n_results: int | None = None,
        engines: str | None = None,
        latency_ms: int | None = None,
        nbytes: int | None = None,
        cache_hit: bool = False,
        error: object = None,
    ) -> None:
        """Record one external call; never raises."""
        try:
            conn = self._conn()
            if conn is None:
                return
            with self._lock:
                self._writes += 1
                prune = self._writes % self.prune_every == 0
            with closing(conn), conn:
                if prune:
                    conn.execute(
                        "DELETE FROM search_calls WHERE ts < ?", (int(time.time()) - self.retention_days * 86400,)
                    )
                conn.execute(
                    "INSERT INTO search_calls (ts, caller, kind, lane, provider, query_hash, "
                    "url_host, n_results, engines, latency_ms, bytes, cache_hit, error) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        int(time.time()),
                        caller,
                        kind,
                        lane,
                        provider,
                        _query_hash(query),
                        (urllib.parse.urlparse(url).hostname or "").lower() if url else None,
                        n_results,
                        engines,
                        latency_ms,
                        nbytes,
                        1 if cache_hit else 0,
                        (str(error)[:200] if error else None),
                    ),
                )
        except Exception as exc:
            log.warning("research_ledger_write_failed", err=repr(exc))

    def metrics(self) -> str:
        """The ledger as Prometheus exposition text.

        UNKNOWN IS NOT ZERO: an unreadable ledger emits `research_ledger_up 0` and NOTHING ELSE --
        zeroed counters would make a broken ledger read exactly like a quiet night. Call/error/
        cache/byte series are LIFETIME totals (counters); latency ships as `_sum` + `_count` so
        rate(sum)/rate(count) gives a windowed mean that survives aggregation. No host or query
        hash is ever a label: /metrics is an open path on the docker network."""
        out = [
            "# HELP research_ledger_up whether the search ledger could be read at scrape time",
            "# TYPE research_ledger_up gauge",
        ]
        conn = self._conn()
        if conn is None:
            return "\n".join([*out, "research_ledger_up 0"]) + "\n"
        try:
            rows = conn.execute(
                "SELECT kind, provider, COUNT(*), "
                "       SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END), "
                "       SUM(cache_hit), SUM(bytes), SUM(n_results), "
                "       SUM(latency_ms), "
                "       SUM(CASE WHEN latency_ms IS NOT NULL THEN 1 ELSE 0 END), "
                "       MAX(ts) "
                "FROM search_calls GROUP BY kind, provider"
            ).fetchall()
            newest = conn.execute("SELECT MAX(ts) FROM search_calls").fetchone()[0]
        except Exception as exc:
            log.warning("research_ledger_metrics_failed", err=repr(exc))
            return "\n".join([*out, "research_ledger_up 0"]) + "\n"
        finally:
            conn.close()
        out.append("research_ledger_up 1")
        for name, typ, help_, idx in _FAMILIES:
            out += [f"# HELP {name} {help_}", f"# TYPE {name} {typ}"]
            # A (kind, provider) whose every row left this column NULL never MEASURED it (a fetch
            # has no n_results): omit the series rather than print a measured-looking 0.
            out += [
                f'{name}{{kind="{_esc(r[0])}",provider="{_esc(r[1])}"}} {int(r[idx])}'
                for r in rows
                if r[idx] is not None
            ]
        # Freshness: a ledger that is readable but has stopped GAINING rows is its own failure.
        out.append("# HELP research_ledger_newest_call_timestamp_seconds unix ts of the newest recorded call")
        out.append("# TYPE research_ledger_newest_call_timestamp_seconds gauge")
        if newest is not None:  # an EMPTY table omits it: unix 0 would page as a 56-year-old ledger
            out.append(f"research_ledger_newest_call_timestamp_seconds {int(newest)}")
        return "\n".join(out) + "\n"
