"""knowledge -- the reference-knowledge store as an API serves it: ranked search, batched ingest.

`search` is FTS candidates -> rerank -> relevance floor -> budget, SOURCE-tagged per document;
'' when nothing clears the floor, so a model falls back to web search. Storage is
`repositories/knowledge_repo.py`.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from content_data.observe import degraded
from content_data.research.domain.chunking import CHUNK_SIZE, chunk_page
from content_data.research.repositories.knowledge_repo import KnowledgeRepo
from content_data.research.usecases.ports import Rerank

log: Any = structlog.get_logger("research.knowledge")

BUDGET = 6000  # chars returned per search
#: RELEVANCE FLOOR (2026-07-30, 0-1 reranker scale). Without it a question the corpus does not
#: cover ("Kelly criterion") got ~6,000 chars of confidently SOURCE-tagged unrelated material.
MIN_SCORE = 0.15
RERANK_OVER = 4  # fewer candidates than this are returned in bm25 order, unreranked
RERANK_TIMEOUT_S = 20.0
INGEST_MAX_DOCS = 200


class Knowledge:
    def __init__(self, repo: KnowledgeRepo, rerank: Rerank):
        self.repo = repo
        self.rerank = rerank

    def stats(self) -> dict[str, Any]:
        return self.repo.stats()

    def search(self, query: str, budget: int = BUDGET) -> str:
        rows = self.repo.candidates(query)
        if not rows:
            return ""
        order = list(range(len(rows)))
        if len(rows) > RERANK_OVER:
            try:
                scores = self.rerank(query, [r[0][:CHUNK_SIZE] for r in rows], RERANK_TIMEOUT_S)
                order = [i for i in sorted(order, key=lambda i: -scores[i]) if scores[i] >= MIN_SCORE]
            except Exception as exc:  # fail open to bm25 order: unranked knowledge still answers
                log.warning("research_knowledge_rerank_failed", err=repr(exc)[:200])
                degraded(f"research knowledge rerank failed, bm25 order kept: {exc!r}"[:200])
        out: list[str] = []
        used, seen_doc = 0, None
        for i in order:
            text, url, title, ts = rows[i]
            hdr = ""
            if url != seen_doc:
                day = time.strftime("%Y-%m-%d", time.gmtime(ts or 0))
                hdr = f"SOURCE: {url}\nTITLE: {title or '-'} (reference knowledge, ingested {day})\n"
                seen_doc = url
            entry = hdr + text + "\n"
            if out and used + len(entry) > budget:
                continue
            out.append(entry)
            used += len(entry)
            if used >= budget:
                break
        return "\n".join(out)

    def ingest(self, docs: list[dict[str, Any]]) -> dict[str, Any]:
        """Upsert up to INGEST_MAX_DOCS documents; the per-status counts plus the store's stats."""
        counts = {"added": 0, "updated": 0, "unchanged": 0, "error": 0, "chunks": 0}
        for d in docs[:INGEST_MAX_DOCS]:
            status, n = self.repo.ingest(d or {}, chunk_page)
            counts[status] += 1
            counts["chunks"] += n
        log.info("research_knowledge_ingest", **counts)
        return dict(counts, stats=self.repo.stats())
