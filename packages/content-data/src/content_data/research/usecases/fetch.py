"""fetch -- the ONE page-fetch path: refusal policy, two cache tiers, two fetch tiers, one ledger row.

Shared by a model's `fetch_page` tool and the evidence usecase, so the SSRF guard and the domain
policy exist exactly once.

Ledger provider names (`crawl4ai`, `urllib`, `cache`, `cache_xreq`, `fail`, `refused`) are what a
consumer's metrics and mirrors group on, so a rename here reads as one provider dying and another
being born.
"""

from __future__ import annotations

import time
import urllib.parse
from collections.abc import Callable
from typing import Any

import structlog

from content_data.observe import degraded
from content_data.research.domain.chunking import (
    FETCH_BUDGET,
    FETCH_WHOLE_UNDER,
    chunk_page,
    page_title,
    pick_within_budget,
    rerank_candidates,
)
from content_data.research.domain.policy import BLOCKED_FETCH_DOMAINS, fetch_refusal_rule
from content_data.research.usecases.ports import Ledger, PageCache, PlainFetch, Renderer, Rerank

log: Any = structlog.get_logger("research.fetch")

FAILED = "fetch failed:"
RERANK_TIMEOUT_S = 30.0


def refusal_reason(url: str, is_internal: Callable[[str], bool]) -> tuple[str, str] | None:
    """(rule, message) for a URL that must not be fetched, or None. Pure apart from the DNS
    lookup behind `is_internal` (the SSRF guard). The model's context holds untrusted web text,
    so every requested URL is attacker-influenced."""
    if not (url or "").startswith(("http://", "https://")):
        return "invalid", "invalid url"
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    rule = fetch_refusal_rule(host)
    if rule is not None and rule[0] == "paywalled":
        return rule[0], (
            f"blocked: {host} paywalls automated access - do not retry this URL; "
            "use its search snippet or fetch a different source"
        )
    if rule is not None:
        return rule[0], "blocked: " + BLOCKED_FETCH_DOMAINS[rule[1]]
    if is_internal(host):
        return "internal", (
            f"blocked: {host} resolves to a private, loopback or unresolvable "
            "address - only public internet pages can be fetched"
        )
    return None


class Fetcher:
    def __init__(
        self,
        renderer: Renderer,
        plain: PlainFetch,
        cache: PageCache,
        ledger: Ledger,
        rerank: Rerank,
        is_internal: Callable[[str], bool],
    ):
        self.renderer = renderer
        self.plain = plain
        self.cache = cache
        self.ledger = ledger
        self.rerank = rerank
        self.is_internal = is_internal

    def refusal(self, url: str, caller: str | None = None) -> str | None:
        """Why `url` must NOT be fetched, or None. EVERY refusal is a ledger row (2026-11-25):
        kind=fetch, provider=refused, lane = the rule. Not an error (error stays NULL): a refusal
        is the policy working, and counting it as one would trip SearchProviderErrorRateHigh."""
        reason = refusal_reason(url, self.is_internal)
        if reason is None:
            return None
        lane, why = reason
        log.info("research_fetch_refused", url=(url or "")[:90], rule=lane)
        self.ledger.write(
            "fetch", "refused", lane=lane, caller=caller, nbytes=0, latency_ms=0, url=url if lane != "invalid" else None
        )
        return why

    def _raw(self, url: str) -> tuple[str, str]:
        """Full cleaned page (renderer first, plain fallback) -> (text, source)."""
        text = self.renderer.fetch(url)
        if text:
            return text, "crawl4ai"
        try:
            return self.plain.fetch_text(url), "urllib"
        except Exception as exc:  # the ledger row below carries it as the error
            return f"{FAILED} {exc}", "fail"

    def text(self, url: str, cache: dict[str, str] | None = None, caller: str | None = None) -> tuple[str, str]:
        """The full cleaned page through both cache tiers, plus its ledger row -> (text, source).
        Callers MUST clear `refusal(url)` first. `text` may be '' or 'fetch failed: ...'.

        TWO cache tiers, distinct in the ledger: `cache` = the per-request dict (one research
        loop re-reading a URL), `cache_xreq` = the SQLite tier (a LATER request). A cache hit is
        ledgered with cache_hit=True: it costs nothing externally."""
        t0 = time.time()
        if cache is not None and url in cache:
            text, source = cache[url], "cache"
        else:
            hit = self.cache.get(url)
            if hit is not None:
                text, source = hit, "cache_xreq"
            else:
                text, source = self._raw(url)
                if text and not text.startswith(FAILED):
                    self.cache.put(url, text)
            if cache is not None and text and not text.startswith(FAILED):
                cache[url] = text
        ms = int((time.time() - t0) * 1000)
        log.info("research_fetch", url=url[:90], source=source, chars=len(text), ms=ms)
        self.ledger.write(
            "fetch",
            source,
            url=url,
            caller=caller,
            nbytes=len(text) if text else 0,
            latency_ms=ms,
            cache_hit=source.startswith("cache"),
            error=text if text.startswith(FAILED) else None,
        )
        return text, source

    def page(
        self,
        url: str,
        focus: str | None = None,
        query: str | None = None,
        cache: dict[str, str] | None = None,
        caller: str | None = None,
    ) -> str:
        """The most query-relevant content from ANYWHERE in the page (chunk + rerank), not a
        blind prefix. `query` is the rerank target and defaults to `focus`."""
        refused = self.refusal(url, caller=caller)
        if refused:
            return refused
        q = (query or focus or "").strip()
        text, _ = self.text(url, cache=cache, caller=caller)
        if text.startswith(FAILED):
            return text
        if not text:
            return "(no readable text)"
        if len(text) <= FETCH_WHOLE_UNDER:
            body = text  # short page -> whole, skip rerank
        elif not q:
            body = text[:FETCH_BUDGET]  # nothing to rank against -> head
        else:
            body = self._pick(q, chunk_page(text)) or text[:FETCH_BUDGET]
        title = page_title(text)
        return f"SOURCE: {url}\n" + (f"TITLE: {title}\n" if title else "") + body

    def _pick(self, query: str, chunks: list[str]) -> str:
        """Rerank the candidates and keep the best within FETCH_BUDGET in document order;
        fail open to the candidates' head on any reranker error."""
        if not chunks:
            return ""
        if len(chunks) == 1:
            return chunks[0][:FETCH_BUDGET]
        cand = rerank_candidates(query, chunks)
        try:
            scores = self.rerank(query, cand, RERANK_TIMEOUT_S)
        except Exception as exc:
            log.warning("research_fetch_rerank_failed", err=repr(exc)[:200])
            degraded(f"research fetch rerank failed, page prefix returned: {exc!r}"[:200])
            return "\n\n".join(cand)[:FETCH_BUDGET]
        return pick_within_budget(cand, scores, FETCH_BUDGET)

    def evidence_text(self, url: str, caller: str | None = None) -> str | None:
        """build_spans' fetch_text: the SAME refusal policy and cache/ledger path as `page`,
        None for anything refused or unreadable."""
        if self.refusal(url, caller=caller):
            return None
        text, _ = self.text(url, caller=caller)
        return None if (not text or text.startswith(FAILED)) else text
