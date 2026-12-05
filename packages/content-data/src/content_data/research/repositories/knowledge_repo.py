"""knowledge.db -- curated REFERENCE knowledge, chunked + FTS5. ALL its SQL.

Fed by the caller's ingest route (one document per call). Chunked with the same table-aware chunker
as a page fetch (the caller passes it in), FTS5-indexed; the rerank + relevance floor are the search
usecase's. A mirror may copy `docs` and `chunks`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

import structlog

from content_data.research.repositories.stores import fts_candidates, open_store

log: Any = structlog.get_logger("research.knowledge")

#: Per-doc content cap on ingest.
DOC_MAX = 500_000
#: FTS candidates handed to the search rerank.
CANDIDATES = 24

_SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE NOT NULL, title TEXT, tags TEXT,
    content_hash TEXT, fetched_at INTEGER, chunk_count INTEGER);
CREATE TABLE IF NOT EXISTS chunks(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL, seq INTEGER, text TEXT);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content=chunks, content_rowid=id);
"""


def _prepare(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)


class KnowledgeRepo:
    def __init__(self, path: str):
        self.path = path

    def _conn(self) -> sqlite3.Connection:
        return open_store(self.path, 10, _prepare)

    def ingest(self, doc: dict[str, Any], chunk: Callable[[str], list[str]]) -> tuple[str, int]:
        """Upsert one `{url, title, content, tags?}` -> (`added|updated|unchanged|error`, chunks).

        REJECTS PLACEHOLDER POSTS AT THE BOUNDARY (2026-07-30): the source publishes "Coming Soon:
        <topic>" stubs that competed for rerank slots against real material, and deleting them
        post-hoc is futile -- the scraper re-adds them next run."""
        url = (doc.get("url") or "").strip()
        content = (doc.get("content") or "")[:DOC_MAX]
        if not url or len(content.strip()) < 50:
            return "error", 0
        title = (doc.get("title") or "").strip()
        if re.match(r"^\s*coming soon\b", title, re.I) and len(content) < 4000:
            log.info("research_knowledge_placeholder_skipped", title=title[:60])
            return "unchanged", 0
        h = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32]
        tags = json.dumps(doc.get("tags") or [])
        with closing(self._conn()) as conn, conn:
            row = conn.execute("SELECT id, content_hash FROM docs WHERE url=?", (url,)).fetchone()
            if row and row[1] == h:
                return "unchanged", 0
            pieces = chunk(content)
            now = int(time.time())
            if row:  # changed content: replace its chunks
                doc_id = row[0]
                for (cid,) in conn.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,)).fetchall():
                    conn.execute(
                        "INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', ?, "
                        "(SELECT text FROM chunks WHERE id=?))",
                        (cid, cid),
                    )
                conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
                conn.execute(
                    "UPDATE docs SET title=?, tags=?, content_hash=?, fetched_at=?, chunk_count=? WHERE id=?",
                    (doc.get("title"), tags, h, now, len(pieces), doc_id),
                )
                status = "updated"
            else:
                cur = conn.execute(
                    "INSERT INTO docs(url, title, tags, content_hash, fetched_at, chunk_count) VALUES (?,?,?,?,?,?)",
                    (url, doc.get("title"), tags, h, now, len(pieces)),
                )
                doc_id = cur.lastrowid
                status = "added"
            for i, piece in enumerate(pieces):
                cur = conn.execute("INSERT INTO chunks(doc_id, seq, text) VALUES (?,?,?)", (doc_id, i, piece))
                conn.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?,?)", (cur.lastrowid, piece))
        return status, len(pieces)

    def count(self) -> int | None:
        """Docs stored; None when the store cannot be read -- UNKNOWN IS NOT ZERO (a caller that
        only gates on "any docs?" treats both as no, but /readyz and /knowledge must tell them apart)."""
        try:
            with closing(self._conn()) as conn, conn:
                return int(conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
        except Exception as exc:
            log.warning("research_knowledge_unreadable", err=repr(exc))
            return None

    def stats(self) -> dict[str, Any]:
        """`{up, docs, chunks, newest_ingest_ts}`; an unreadable store is `{up: False}` and NO
        counts -- zeroed counts would make a broken store read exactly like an empty one."""
        try:
            with closing(self._conn()) as conn, conn:
                docs, chunks = conn.execute(
                    "SELECT (SELECT COUNT(*) FROM docs), (SELECT COUNT(*) FROM chunks)"
                ).fetchone()
                newest = conn.execute("SELECT MAX(fetched_at) FROM docs").fetchone()[0]
            return {"up": True, "docs": docs, "chunks": chunks, "newest_ingest_ts": newest}
        except Exception as exc:
            log.warning("research_knowledge_unreadable", err=repr(exc))
            return {"up": False}

    def candidates(self, query: str) -> list[tuple[str, str, str, int]]:
        """Up to CANDIDATES `(text, url, title, fetched_at)` by bm25; [] on no match or failure."""
        return fts_candidates(
            self._conn,
            query,
            """SELECT c.text, d.url, d.title, d.fetched_at FROM chunks_fts f
               JOIN chunks c ON c.id = f.rowid JOIN docs d ON d.id = c.doc_id
               WHERE chunks_fts = ? ORDER BY bm25(chunks_fts) LIMIT ?""",
            CANDIDATES,
            event="research_knowledge_search_failed",
        )
