"""evidence -- search -> fetch -> chunk -> rerank -> dated spans, no language model.

The span assembly itself is `evidence_spans.build_spans`; this usecase binds it to `Search`,
the `Fetcher` and the rerank port, and reports what it dropped.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from typing import Any

import structlog

from content_data.research.usecases.evidence_spans import build_spans, within_recency
from content_data.research.usecases.fetch import Fetcher
from content_data.research.usecases.ports import Ledger, Rerank
from content_data.research.usecases.search import RECENCY_DAYS, Search

log: Any = structlog.get_logger("research.evidence")

#: The whole call must answer inside the caller's 30 s timeout: the rerank gets what is LEFT of
#: this budget, and a rerank that cannot finish in time fails open to lexical order
#: (`ranked: "lexical"`) instead of a client timeout with no spans at all.
EVIDENCE_BUDGET_S = 24.0
EVIDENCE_MIN_RERANK_S = 2.0


def budget_rerank(
    rerank: Rerank, t0: float, budget_s: float = EVIDENCE_BUDGET_S
) -> Callable[[str, list[str]], list[float]]:
    """build_spans' rerank(query, docs): the port, given only what is left of the budget."""

    def call(query: str, docs: list[str]) -> list[float]:
        left = budget_s - (time.time() - t0)
        if left < EVIDENCE_MIN_RERANK_S:
            raise TimeoutError(f"evidence budget spent before rerank ({left:.1f}s left)")
        return rerank(query, docs, left)

    return call


class Evidence:
    def __init__(
        self, search: Search, fetcher: Fetcher, rerank: Rerank, ledger: Ledger, budget_s: float = EVIDENCE_BUDGET_S
    ):
        self.search = search
        self.fetcher = fetcher
        self.rerank = rerank
        self.ledger = ledger
        self.budget_s = budget_s

    def run(
        self,
        query: str,
        recency: str | None = "week",
        k: int = 6,
        fetch_top: int = 3,
        caller: str | None = None,
        asof: dt.date | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """-> (http_status, body). One `evidence` ledger row per call beside the search/fetch rows
        it caused (same caller). `asof` = the day a REPLAY stands on: recency counts back from it.

        NEWS LANE, NO time_range (DB3, 2026-09-27): the engines that honour time_range return
        no publish dates (0% dated vs 100% for the ones that ignore it), and a span is citable
        only with a date. Recency is applied HERE, on the dates the hits carry."""
        t0 = time.time()
        hits, meta = self.search.hits(query, recency=None, category="news", caller=caller)
        if hits is None:
            ms = int((time.time() - t0) * 1000)
            self.ledger.write(
                "evidence", "composite", query=query, caller=caller, n_results=0, latency_ms=ms, error=meta["error"]
            )
            return 502, {"error": meta["error"], "query": query, "latency_ms": ms}
        hits, n_stale = within_recency(hits, RECENCY_DAYS.get(recency or ""), self.search.today(), asof=asof)
        spans, stats = build_spans(
            query,
            hits,
            lambda u: self.fetcher.evidence_text(u, caller),
            budget_rerank(self.rerank, t0, self.budget_s),
            k=k,
            fetch_top=fetch_top,
            fetch_timeout=max(3.0, min(12.0, self.budget_s - (time.time() - t0) - 6.0)),
        )
        ms = int((time.time() - t0) * 1000)
        n_dated = sum(1 for s in spans if s.get("published"))
        log.info(
            "research_evidence",
            query=query[:60],
            n_hits=len(hits),
            n_stale=n_stale,
            n_fetched=stats["n_fetched"],
            n_spans=len(spans),
            n_dated=n_dated,
            ranked=stats["ranked"],
            seconds=round(ms / 1000, 1),
        )
        self.ledger.write("evidence", "composite", query=query, caller=caller, n_results=len(spans), latency_ms=ms)
        return 200, {
            "query": query,
            "spans": spans,
            "n_search": len(hits),
            "n_fetched": stats["n_fetched"],
            "ranked": stats["ranked"],
            "n_dated": n_dated,
            "n_stale": n_stale,
            "recency_dropped": bool(meta.get("recency_dropped")),
            "latency_ms": ms,
        }
