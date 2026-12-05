"""stores -- where the research SQLite stores live: ONE directory, fixed file names.

A research service keeps six SQLite files under one data directory. Each once had its own path
setting, but every deployment set each one to `<dir>/<the name here>` and nothing else ever did, so
they collapse to the one directory knob plus these names. A mirror or a backup walks the same
directory by the same names.

`signal.db` is written by a separate signal ingest (its only writer); the research service opens it
read-only to feed its FTS shadow.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import structlog

from content_data.research.domain.text import fts_query

log: Any = structlog.get_logger("research.stores")

MEMORY = "memory.db"
KNOWLEDGE = "knowledge.db"
LEDGER = "ledger.db"
# Cross-request page cache. DELIBERATELY not in the backup's research bundle and not mirrored:
# disposable by definition; losing it costs one re-fetch per URL.
FETCH_CACHE = "fetch_cache.db"
SIGNALS = "signal.db"
SIGNALS_FTS = "signals-fts.db"


@dataclass(frozen=True)
class StorePaths:
    memory: str
    knowledge: str
    ledger: str
    fetch_cache: str
    signals: str
    signals_fts: str

    @classmethod
    def under(cls, data_dir: str) -> StorePaths:
        d = PurePosixPath(data_dir)  # the container's mount: posix on every host the tests run
        return cls(
            memory=str(d / MEMORY),
            knowledge=str(d / KNOWLEDGE),
            ledger=str(d / LEDGER),
            fetch_cache=str(d / FETCH_CACHE),
            signals=str(d / SIGNALS),
            signals_fts=str(d / SIGNALS_FTS),
        )


def open_store(path: str, timeout: float, setup: Callable[[sqlite3.Connection], object]) -> sqlite3.Connection:
    """`sqlite3.connect(path)` then `setup(conn)` (pragmas, schema). A setup that raises closes the
    handle before re-raising: a store that cannot be prepared must not leak an open database."""
    conn = sqlite3.connect(path, timeout=timeout)
    try:
        setup(conn)
    except BaseException:
        conn.close()
        raise
    return conn


class LazySchemaStore:
    """A SQLite store that opens per call and applies its schema on the FIRST successful open.
    Fail-open: an unopenable file logs `open_event` and returns None, never raises -- the ledger
    and the fetch cache must never break the request path they meter."""

    SCHEMA = ""
    OPEN_EVENT = "research_store_open_failed"

    def __init__(self, path: str):
        self.path = path
        self._ready = False

    def _conn(self) -> sqlite3.Connection | None:
        try:
            conn = open_store(self.path, 5, lambda c: None if self._ready else c.executescript(self.SCHEMA))
            self._ready = True
            return conn
        except Exception as exc:
            log.warning(self.OPEN_EVENT, err=repr(exc))
            return None


def fts_candidates(
    conn: Callable[[], sqlite3.Connection], query: str | None, sql: str, limit: int, *, event: str
) -> list[Any]:
    """Rows of `sql` (binds: the FTS5 expression, then `limit`) for `query`; [] on an empty
    expression, no match, or any failure (logged as `event`). The one FTS recall shape the
    memory and knowledge stores share."""
    try:
        q = fts_query(query)
        if not q:
            return []
        with closing(conn()) as c, c:  # `with c` commits only; `closing` releases the handle
            return c.execute(sql, (q, limit)).fetchall()
    except Exception as exc:
        log.warning(event, err=repr(exc))
        return []
