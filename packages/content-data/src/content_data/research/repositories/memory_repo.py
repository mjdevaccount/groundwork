"""memory.db -- every successful web-grounded answer, FTS5-indexed. ALL its SQL.

The research memory: new requests recall similar prior findings as context. This repo stores and
returns FTS candidates; the rerank, the relevance floor and the age decay that pick from them are
the recall usecase's. A mirror may copy `research` elsewhere.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing
from typing import Any

import structlog

from content_data.research.domain.text import fts_query
from content_data.research.repositories.stores import fts_candidates, open_store

log: Any = structlog.get_logger("research.memory")

#: Answers shorter than this (or a parenthesised failure line) are not stored.
MIN_ANSWER = 200
#: FTS candidates handed to the recall rerank.
CANDIDATES = 12

_SCHEMA = """
CREATE TABLE IF NOT EXISTS research(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    model TEXT, question TEXT, answer TEXT, sources TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS research_fts
    USING fts5(question, answer, content=research, content_rowid=id);
"""


def question_key(question: str) -> str:
    """The dedup key: the first 300 chars, whitespace-collapsed, lowercased. One upstream job wrote
    216 rows 87% similar that diverged at char ~620 on a regenerated phrase; the first 300 chars
    carry the actual question, the tail is generated context."""
    return re.sub(r"\s+", " ", question).strip().lower()[:300]


def _prepare(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.create_function("qkey", 1, lambda q: question_key(q or ""), deterministic=True)
    conn.executescript(_SCHEMA)


class MemoryRepo:
    def __init__(self, path: str):
        self.path = path

    def _conn(self) -> sqlite3.Connection:
        return open_store(self.path, 10, _prepare)

    def store(self, model: str, question: str, answer: str, fetched: Iterable[str] | None = None) -> None:
        """Persist a completed research answer; an identical question (by `question_key`) REPLACES
        its prior rows (freshest answer wins). Fail-open: memory never breaks the request path.

        Sources prefer the URLs the loop ACTUALLY FETCHED (2026-07-30: the model cites by outlet
        name, so scraping the answer stored an empty list for 17.5% of rows); scraped URLs merge in
        after them, since an answer can cite something it did not fetch."""
        try:
            if len(answer or "") < MIN_ANSWER or answer.startswith("("):
                return
            q = (question or "")[:2000]
            urls: list[str] = []
            for u in [*(fetched or []), *re.findall(r"https?://[^\s\)\]>\"']+", answer)]:
                if u and u not in urls:
                    urls.append(u)
            with closing(self._conn()) as conn, conn:
                # The SAME key both sides (upstream compared a whitespace-collapsed key to a
                # merely lowercased column, so a stored double-space question never deduped).
                old = [
                    r[0]
                    for r in conn.execute(
                        "SELECT id FROM research WHERE qkey(question) = ?", (question_key(q),)
                    ).fetchall()
                ]
                for rid in old:
                    conn.execute(
                        "INSERT INTO research_fts(research_fts, rowid, question, answer) "
                        "SELECT 'delete', id, question, answer FROM research WHERE id=?",
                        (rid,),
                    )
                    conn.execute("DELETE FROM research WHERE id=?", (rid,))
                cur = conn.execute(
                    "INSERT INTO research(ts, model, question, answer, sources) VALUES (?,?,?,?,?)",
                    (int(time.time()), model, q, answer[:8000], json.dumps(urls[:12])),
                )
                conn.execute(
                    "INSERT INTO research_fts(rowid, question, answer) VALUES (?,?,?)",
                    (cur.lastrowid, q, answer[:8000]),
                )
        except Exception as exc:
            log.warning("research_memory_store_failed", err=repr(exc))

    def candidates(self, question: str) -> list[tuple[int, str, str]]:
        """Up to CANDIDATES `(ts, question, answer)` by bm25; [] on no match or any failure."""
        return fts_candidates(
            self._conn,
            question,
            """SELECT r.ts, r.question, r.answer FROM research_fts f
               JOIN research r ON r.id = f.rowid
               WHERE research_fts = ? ORDER BY bm25(research_fts) LIMIT ?""",
            CANDIDATES,
            event="research_memory_recall_failed",
        )

    def recent(self, limit: int = 20, q: str | None = None) -> list[dict[str, Any]]:
        """Recent (or FTS-matching) stored research, newest first -- the `/memory` API. An all-
        numeric / punctuation-only `q` builds an empty MATCH (an fts5 syntax error), so it lists
        recent rows instead of silently returning []."""
        try:
            fq = fts_query(q) if q else ""
            with closing(self._conn()) as conn, conn:
                if fq:
                    rows = conn.execute(
                        """SELECT r.ts, r.model, r.question, r.answer, r.sources
                           FROM research_fts f JOIN research r ON r.id = f.rowid
                           WHERE research_fts = ? ORDER BY bm25(research_fts) LIMIT ?""",
                        (fq, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT ts, model, question, answer, sources FROM research ORDER BY ts DESC, id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
            return [
                {"ts": r[0], "model": r[1], "question": r[2], "answer": r[3], "sources": json.loads(r[4] or "[]")}
                for r in rows
            ]
        except Exception as exc:
            log.warning("research_memory_list_failed", err=repr(exc))
            return []
