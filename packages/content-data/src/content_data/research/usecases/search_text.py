"""search_text -- a research loop's view of a search: one formatted string, plus the optional auto-read.

Formatting and enrichment live HERE and nowhere else; everything upstream (lane, recency, rerank,
dates, paywall knowledge, the ledger row) is `Search.hits`, shared with the JSON route. The string
is the shape a consumer's model is tuned on, so tests pin it.

ENRICH (the shallow-tier boost): the FIRST search of a request auto-reads its top hit inline, because a
weak model punts on snippets. RELEVANCE-GATED on the score of the hit actually read (>= ENRICH_MIN_SCORE,
0-1 reranker scale): weak search is exactly when the top result is junk, and junk makes answers worse.
"""

from __future__ import annotations

from typing import Any

import structlog

from content_data.research.usecases.fetch import Fetcher
from content_data.research.usecases.search import Search

log: Any = structlog.get_logger("research.search_text")

ENRICH_MIN_SCORE = 0.50

_NOTE = {
    "paywalled": "  [paywalled - snippet only, do NOT fetch_page this url]\n",
    "unfetchable": "  [unfetchable for us - snippet only, fetch the original publisher instead]\n",
}


def format_hits(hits: list[dict[str, Any]]) -> str:
    """The hits as the model reads them. An undated hit is MARKED (undated): omitting the label let it
    read like a dated one while the prompt asserted every result carried a date. Pure."""
    out = []
    for h in hits:
        dated = f" (published {h['published']})" if h["published"] else " (undated)"
        out.append(f"- {h['title']}{dated}\n  url: {h['url']}\n{_NOTE.get(h['flag'], '')}  {h['snippet']}")
    return "\n".join(out)


def enrich_target(hits: list[dict[str, Any]], ranked_scores: list[float]) -> str:
    """The url to auto-read: the first fetchable hit, only while its OWN score clears the floor (falling
    through to rank 1/2 must not read a hit whose relevance was never checked); '' for none. Pure."""
    if not ranked_scores or ranked_scores[0] < ENRICH_MIN_SCORE:
        return ""
    for idx, h in enumerate(hits):
        if not h["url"] or h["flag"]:
            continue
        if idx < len(ranked_scores) and ranked_scores[idx] < ENRICH_MIN_SCORE:
            return ""
        return str(h["url"])
    return ""


class SearchText:
    def __init__(self, search: Search, fetcher: Fetcher, *, caller: str = "model"):
        self.search = search
        self.fetcher = fetcher
        self.caller = caller

    def run(
        self,
        query: str,
        recency: str | None = None,
        category: str | None = None,
        *,
        enrich: bool = False,
        cache: dict[str, str] | None = None,
    ) -> str:
        hits, meta = self.search.hits(query, recency, category, caller=self.caller)
        if hits is None:
            return str(meta["error"])
        if not hits:
            return "no results"
        text = format_hits(hits)
        scores = meta.get("ranked_scores") or []
        if enrich and len(scores) >= 2:
            # PHASE-0 observational gate for "auto-read top-2" (pre-registered 2026-08-03): park it unless
            # rank 2 clears the floor AND is fetchable in >= 25% of these lines over a week.
            h2 = hits[1] if len(hits) > 1 else None
            log.info(
                "research_enrich_p0",
                s0=round(scores[0], 3),
                s1=round(scores[1], 3),
                rank2_fetchable=bool(h2 and h2["url"] and not h2["flag"]),
            )
        url = enrich_target(hits, scores) if enrich else ""
        if url:
            page = self.fetcher.page(url, focus=query, query=query, cache=cache, caller=f"{self.caller}_enrich")
            text += (
                f"\n\nAUTO-READ PAGE ({url}) - the top-ranked search result, fetched for you; it may not "
                f"be the best source, so judge it as you would any other:\n{page}"
            )
        return text
