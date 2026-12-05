"""fetch_cache.db -- a cross-request page cache (TTL 1 h). ALL its SQL.

Measured before it was built: 480 of 803 fetch rows (59.8%) were same-host, same-hour repeats.
Disposable by definition -- not backed up, not mirrored; losing it costs one re-fetch per URL. A
cache that cannot open degrades to fetching, never to failing. Its TTL / row / size limits are
constants: no deployment ever tuned them.
"""

from __future__ import annotations

import hashlib
import time
from contextlib import closing
from typing import Any

import structlog

from content_data.research.domain.text import canonical_url
from content_data.research.repositories.stores import LazySchemaStore

log: Any = structlog.get_logger("research.fetch_cache")

TTL_S = 3600
MAX_ROWS = 2000
#: Bodies shorter than this are NOT cached. A bot wall / consent shell that comes back HTTP 200
#: must not be re-served for an hour to every request; real article bodies are KBs.
MIN_CHARS = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fetch_cache (
    url      TEXT PRIMARY KEY,   -- canonical_url()
    ts       INTEGER NOT NULL,
    body     TEXT NOT NULL,
    sha      TEXT NOT NULL,      -- sha256[:16] of body; identifies syndication
    nbytes   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS fetch_cache_ts ON fetch_cache(ts);
CREATE INDEX IF NOT EXISTS fetch_cache_sha ON fetch_cache(sha);
"""


class FetchCacheRepo(LazySchemaStore):
    SCHEMA = _SCHEMA
    OPEN_EVENT = "research_fetch_cache_open_failed"

    def __init__(self, path: str, *, ttl_s: int = TTL_S, max_rows: int = MAX_ROWS, min_chars: int = MIN_CHARS):
        super().__init__(path)
        self.ttl_s = ttl_s
        self.max_rows = max_rows
        self.min_chars = min_chars

    def get(self, url: str) -> str | None:
        """Fresh body for `url`, or None. Never raises."""
        try:
            conn = self._conn()
            if conn is None:
                return None
            with closing(conn), conn:
                row = conn.execute("SELECT body, ts FROM fetch_cache WHERE url = ?", (canonical_url(url),)).fetchone()
            if row and (time.time() - row[1]) < self.ttl_s:
                return str(row[0])
        except Exception as exc:
            log.warning("research_fetch_cache_read_failed", err=repr(exc))
        return None

    def put(self, url: str, body: str) -> str | None:
        """Store a fetched body -> its content sha, or None (refused / failed). Never raises.

        Prunes by AGE first and only then by count, so a burst of fetches cannot evict entries
        that are still inside their TTL while leaving expired ones behind."""
        if not body or len(body) < self.min_chars:
            return None
        try:
            conn = self._conn()
            if conn is None:
                return None
            sha = hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()[:16]
            now = int(time.time())
            with closing(conn), conn:
                conn.execute(
                    "INSERT OR REPLACE INTO fetch_cache (url, ts, body, sha, nbytes) VALUES (?,?,?,?,?)",
                    (canonical_url(url), now, body, sha, len(body)),
                )
                conn.execute("DELETE FROM fetch_cache WHERE ts < ?", (now - self.ttl_s,))
                conn.execute(
                    "DELETE FROM fetch_cache WHERE url IN ("
                    "  SELECT url FROM fetch_cache ORDER BY ts DESC LIMIT -1 OFFSET ?)",
                    (self.max_rows,),
                )
            return sha
        except Exception as exc:
            log.warning("research_fetch_cache_write_failed", err=repr(exc))
            return None
