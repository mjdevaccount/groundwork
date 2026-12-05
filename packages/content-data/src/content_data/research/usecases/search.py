"""search -- the ONE search path, as structured data: lanes, recency, rerank, dedup, flags, ledger.

`Search.hits` serves a JSON search route, an MCP endpoint, the evidence usecase and a model loop's
formatted search. Everything upstream of formatting happens here, exactly once: lane resolution,
the zero-under-a-time-filter retry, the rerank with the authority prior, canonical-URL dedup, date
marking, paywall/blocked annotation, one log line and ONE ledger row per call (refused, failed,
zero and hit alike).

The clock (`today`, for the recency window) and the parked-engine table are the consumer's and are
injected: a host clock in UTC is a day ahead of a US-session evening, and which engines a
deployment refuses is deployment policy.
"""

from __future__ import annotations

import datetime as dt
import time
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

import structlog

from content_data.observe import degraded
from content_data.research.domain import lanes
from content_data.research.domain.policy import authority_weight, fetch_refusal_rule
from content_data.research.domain.text import canonical_url
from content_data.research.usecases.evidence_spans import within_recency
from content_data.research.usecases.ports import Ledger, Rerank, SearchProvider

log: Any = structlog.get_logger("research.search")

RECENCIES = ("day", "week", "month", "year")
RECENCY_DAYS = {"day": 1, "week": 7, "month": 31, "year": 366}
#: relevance = the reranker (8 hits); newest = by published date; source = the engine's own order
#: (Reddit hot/top IS the answer). The two non-relevance orders skip the rerank and return more.
RANKS = ("relevance", "newest", "source")
MAX_ORDERED_HITS = 25
RELEVANCE_HITS = 8
RERANK_INPUT = 12
#: A relevance snippet is a TEASER (the loop decides what to fetch); an ordered lane's rows ARE the
#: content (a thread's comments), so they keep their text.
SNIPPET_MAX = {"relevance": 240}
ORDERED_SNIPPET_MAX = 1200
RERANK_TIMEOUT_S = 30.0


def unresponsive_names(unresponsive: list[Any] | None) -> list[str]:
    """Engine NAMES from SearXNG's `unresponsive_engines` ([engine, reason] pairs; a non-pair is
    kept as its string), so a zero can say WHO did not answer."""
    return sorted({str(u[0]) if isinstance(u, (list, tuple)) and u else str(u) for u in unresponsive or ()})


def _ms(t0: float) -> int:
    return int((time.time() - t0) * 1000)


class Search:
    def __init__(
        self,
        searx: SearchProvider,
        rerank: Rerank,
        ledger: Ledger,
        *,
        today: Callable[[], dt.date],
        parked: Mapping[str, str] | None = None,
    ):
        """`today` is the caller's calendar day (recency windows count back from it); `parked` maps
        an engine name to the reason it is refused (`lanes.resolve`)."""
        self.searx = searx
        self.rerank = rerank
        self.ledger = ledger
        self.today = today
        self.parked: dict[str, str] = dict(parked or {})

    def _results(
        self,
        query: str,
        recency: str | None,
        category: str | None,
        engines: list[str] | None,
        n_keep: int,
        window: str | None,
    ) -> tuple[list[dict[str, Any]], int, list[str]]:
        """One SearXNG call. A row DATED before the asked window is dropped (engines that ignore
        time_range); undated rows stay. Raises on provider failure."""
        doc = self.searx.search(query, recency=recency, category=category, engines=engines)
        results, n_stale = within_recency(doc.get("results", []), RECENCY_DAYS.get(window or ""), self.today())
        return results[:n_keep], n_stale, doc.get("unresponsive_engines") or []

    def hits(
        self,
        query: str,
        recency: str | None = None,
        category: str | None = None,
        caller: str | None = None,
        engines: Any = None,
        rank: str | None = None,
    ) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
        """(hits, meta), or (None, {"error": ..., "bad_request"?}) for a refused lane / failed provider.

        hits: [{title, url, snippet, published (''|YYYY-MM-DD), published_at, flag (''|paywalled|unfetchable)}]
        meta: {category, n_results, n_dated, n_stale, rank, recency_dropped, engines, unresponsive,
               latency_ms, ranked_scores (RAW relevance), raw}"""
        t0 = time.time()
        normalized = lanes.normalize_engines(engines)
        registry = self.searx.registry() if lanes.needs_registry(category, normalized) else None
        category, engines, bad = lanes.resolve(category, engines, registry, self.parked)
        if bad:
            self.ledger.write(
                "search",
                "searxng",
                lane="refused",
                query=query,
                caller=caller,
                n_results=0,
                latency_ms=_ms(t0),
                error=bad,
            )
            return None, {"error": bad, "category": category, "bad_request": True}
        rank = rank if rank in RANKS else "relevance"
        n_keep = RERANK_INPUT if rank == "relevance" else MAX_ORDERED_HITS
        window = recency if recency in RECENCIES else None
        recency_dropped = False
        try:
            results, n_stale, unresponsive = self._results(query, window, category, engines, n_keep, window)
        except Exception as exc:
            self.ledger.write(
                "search",
                "searxng",
                lane=category or "general",
                query=query,
                caller=caller,
                n_results=0,
                latency_ms=_ms(t0),
                error=exc,
            )
            return None, {"error": f"search failed: {exc}", "category": category}
        if not results and window:
            # ZERO UNDER A TIME FILTER IS USUALLY THE FILTER (2026-08-25: 42.2% of news-lane searches
            # came back empty on one unreliable filter-honouring engine). Retry once unfiltered; the
            # window still holds for DATED rows, and the meta says the filter was dropped.
            recency_dropped = True
            try:
                results, n_stale, more = self._results(query, None, category, engines, n_keep, window)
                unresponsive = more or unresponsive
            except Exception:
                results = []  # the zero path reports it; the first ledger row stands
        if not results:
            self._log(query, category, recency, recency_dropped, 0, 0, None, t0, unresponsive)
            self.ledger.write(
                "search",
                "searxng",
                lane=category or "general",
                query=query,
                caller=caller,
                n_results=0,
                latency_ms=_ms(t0),
            )
            return [], {
                "category": category,
                "n_results": 0,
                "n_dated": 0,
                "n_stale": n_stale,
                "recency_dropped": recency_dropped,
                "rank": rank,
                "engines": None,
                "unresponsive": unresponsive_names(unresponsive),
                "latency_ms": _ms(t0),
                "ranked_scores": [],
                "raw": [],
            }
        results, ranked_scores = self._order(query, results, rank)
        results = _dedup(results)
        hits, n_dated = _hits(results, rank)
        engines_str = _top_engines(results[: len(hits)])
        self._log(query, category, recency, recency_dropped, len(results), n_dated, engines_str, t0, None)
        self.ledger.write(
            "search",
            "searxng",
            lane=category or "general",
            query=query,
            caller=caller,
            n_results=len(results),
            engines=engines_str or None,
            latency_ms=_ms(t0),
        )
        return hits, {
            "category": category,
            "n_results": len(results),
            "n_dated": n_dated,
            "n_stale": n_stale,
            "rank": rank,
            "recency_dropped": recency_dropped,
            "engines": engines_str or None,
            "unresponsive": unresponsive_names(unresponsive),
            "latency_ms": _ms(t0),
            "ranked_scores": ranked_scores,
            "raw": results,
        }

    def _order(self, query: str, results: list[dict[str, Any]], rank: str) -> tuple[list[dict[str, Any]], list[float]]:
        """newest: by date, undated last (stable). relevance: rerank x authority prior, ONE sort, and
        the RAW relevance returned for the enrich gate -- authority decides ORDER, relevance decides
        whether a page is worth reading. A rerank failure leaves the engine order (unranked is useful)."""
        if rank == "newest":
            return sorted(results, key=lambda x: (x.get("publishedDate") or "")[:19], reverse=True), []
        if rank != "relevance":
            return results, []
        try:
            raw = self.rerank(
                query, [f"{x.get('title', '')} - {x.get('content', '')}" for x in results], RERANK_TIMEOUT_S
            )
            scored = sorted(
                ((i, s * authority_weight(_host(results[i])), s) for i, s in enumerate(raw)), key=lambda t: -t[1]
            )
            return [results[i] for i, _, _ in scored], [s for _, _, s in scored]
        except Exception as exc:
            log.warning("research_search_rerank_failed", err=repr(exc)[:200])
            degraded(f"research search rerank failed, engine order kept: {exc!r}"[:200])
            return results, []

    @staticmethod
    def _log(
        query: str,
        category: str | None,
        recency: str | None,
        dropped: bool,
        n: int,
        n_dated: int,
        engines: str | None,
        t0: float,
        unresponsive: list[Any] | None,
    ) -> None:
        log.info(
            "research_search",
            query=query[:60],
            category=category or "-",
            recency=recency or "-",
            filter_dropped=dropped,
            n_results=n,
            n_dated=n_dated,
            engines=engines or "-",
            seconds=round(time.time() - t0, 1),
            unresponsive=unresponsive_names(unresponsive) or None,
        )


def _host(x: dict[str, Any]) -> str:
    return (urllib.parse.urlparse(x.get("url") or "").hostname or "").lower()


def _dedup(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """CANONICAL-URL DEDUP after the rerank (the better-ranked copy is kept), before the hit cut:
    one share link with two tracking params must not take two of the eight slots."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for x in results:
        cu = canonical_url(x.get("url") or "")
        if cu and cu in seen:
            continue
        seen.add(cu)
        out.append(x)
    if len(out) < len(results):
        log.info("research_search_dupes_dropped", n=len(results) - len(out))
    return out


def _hits(results: list[dict[str, Any]], rank: str) -> tuple[list[dict[str, Any]], int]:
    """The caller-facing rows. `published` stays YYYY-MM-DD (what evidence compares); `published_at`
    is the engine's own timestamp (news freshness is a matter of HOURS)."""
    snip = SNIPPET_MAX.get(rank, ORDERED_SNIPPET_MAX)
    out, n_dated = [], 0
    for x in results[: RELEVANCE_HITS if rank == "relevance" else MAX_ORDERED_HITS]:
        pd = (x.get("publishedDate") or "")[:10]
        n_dated += 1 if pd else 0
        rule = fetch_refusal_rule(_host(x))
        flag = "" if rule is None else ("paywalled" if rule[0] == "paywalled" else "unfetchable")
        out.append(
            {
                "title": x.get("title", ""),
                "url": x.get("url", ""),
                "snippet": (x.get("content") or "")[:snip],
                "published": pd,
                "published_at": x.get("publishedDate") or "",
                "flag": flag,
            }
        )
    return out, n_dated


def _top_engines(rows: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for x in rows:
        for e in x.get("engines") or ([x["engine"]] if x.get("engine") else []):
            counts[e] = counts.get(e, 0) + 1
    return ",".join(k for k, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:3])
