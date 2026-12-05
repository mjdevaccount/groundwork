"""evidence_spans -- turn one search into a handful of citable spans, with NO language model in the loop.

The retrieval half of an agentic research loop without the model: search -> fetch the top few
pages -> chunk -> rerank every candidate against the query -> the best `k` spans, each carrying
the URL it came from, the date the engine reported, and when it was read. The caller writes the
prose.

A LEAF: the fetch, the rerank and the clock are passed IN, so this module does no I/O of its own;
the SSRF guard, the fetch cache and the ledger stay `usecases/fetch.py`'s.

FAIL-OPEN ON RERANK, never on fetch safety: a reranker outage degrades the ORDER to a lexical
overlap score (reported as `ranked="lexical"`, so nobody mistakes it for the cross-encoder); a
page that cannot be fetched simply contributes no page spans, and its search snippet still flows.
"""

from __future__ import annotations

import datetime
import hashlib
import re
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

from content_data.research.domain.text import lexical_overlap, top_by_overlap

# Per page, before rerank: bounds CPU reranker cost. 20 -> 8 (2026-09-27, live replay): ~68
# candidates per call put the rerank at 10-15 s of a 17-28 s call, and every miss was a 30 s
# client timeout. The lexical prefilter keeps the 8 most on-query chunks of each page.
MAX_PAGE_CANDIDATES = 8
MAX_SPANS_PER_URL = 2  # diversity: one long page must not fill every slot


def split_spans(text: str | None, span_chars: int = 700) -> list[str]:
    """Paragraph-first windows of at most `span_chars`: whole paragraphs are packed together,
    and a paragraph longer than a window is cut on sentence ends, then hard-cut."""
    out: list[str] = []
    cur = ""
    for raw in re.split(r"\n\s*\n", text or ""):
        para = re.sub(r"[ \t]+", " ", raw).strip()
        if not para:
            continue
        pieces = [para] if len(para) <= span_chars else _cut(para, span_chars)
        for p in pieces:
            if cur and len(cur) + 2 + len(p) > span_chars:
                out.append(cur)
                cur = ""
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def _cut(para: str, size: int) -> list[str]:
    out: list[str] = []
    cur = ""
    for whole in re.split(r"(?<=[.!?])\s+", para):
        sent = whole
        while len(sent) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(sent[:size])
            sent = sent[size:]
        if cur and len(cur) + 1 + len(sent) > size:
            out.append(cur)
            cur = ""
        cur = f"{cur} {sent}" if cur else sent
    if cur:
        out.append(cur)
    return out


def _span_id(url: str, text: str) -> str:
    return "e" + hashlib.sha1(f"{url}\n{text}".encode("utf-8", "replace")).hexdigest()[:10]


# /2026/09/24/, /2026-09-24-, /20260924/ in a URL PATH. News CMSes put the publish date there;
# it is a fallback for an engine that reported none, and the span says which one it used
# (`published_src`), because a date read off a path is weaker than one the engine carried.
_URL_DATE = re.compile(r"(?<!\d)(20\d\d)[/_-]?(0[1-9]|1[0-2])[/_-]?(0[1-9]|[12]\d|3[01])(?!\d)")


def url_date(url: str | None) -> str | None:
    """YYYY-MM-DD from a news-style URL path, or None. The host is never read (a domain like
    `20260924.example` is not a date), and an impossible calendar day is refused."""
    path = urllib.parse.urlparse(url or "").path
    m = _URL_DATE.search(path)
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def dated(hit: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """-> (published, published_src): the engine's date first, the URL's second.

    Reads a formatted hit (`published`, YYYY-MM-DD) or a raw SearXNG row (`publishedDate`, ISO),
    so search_hits can drop stale rows BEFORE its hit cut with this same rule."""
    pub = hit.get("published") or (hit.get("publishedDate") or "")[:10]
    if pub:
        return str(pub), "engine"
    d = url_date(hit.get("url"))
    return (d, "url") if d else (None, None)


def within_recency[H: Mapping[str, Any]](
    hits: list[H], days: int | None, today: datetime.date, asof: datetime.date | None = None
) -> tuple[list[H], int]:
    """-> (kept, n_dropped). Drops hits whose date (engine or URL) is older than `days` before
    `asof` (default: `today`, the CALLER's calendar day -- never the host's: on a UTC-clocked host a
    bare `date.today()` rolls to tomorrow every evening in a western time zone); an undated hit is
    KEPT, since it cannot be judged. `days=None` keeps everything older. With an explicit `asof` (a
    REPLAY of a past window) a hit dated AFTER it is dropped too: searching today for last Tuesday
    returns this week's stories first, and they would take the top-k slots from the ones that could
    have been known then."""
    day = asof or today
    floor = (day - datetime.timedelta(days=days)).isoformat() if days else ""
    ceil = asof.isoformat() if asof else "9999-12-31"
    kept = [h for h in hits if not (d := dated(h)[0]) or floor <= d <= ceil]
    return kept, len(hits) - len(kept)


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def build_spans(
    query: str,
    hits: list[dict[str, Any]],
    fetch_text: Callable[[str], str | None],
    rerank: Callable[[str, list[str]], Iterable[float]],
    *,
    k: int = 6,
    fetch_top: int = 3,
    span_chars: int = 700,
    fetch_timeout: float = 12.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """-> (spans, stats). `hits` is search_hits' list ({title,url,snippet,published,flag}).

    fetch_text(url) -> page text, or None/"" when the page is refused or unreadable.
    rerank(query, docs) -> one relevance score per doc, same order; may raise.

    Candidates are every hit's snippet (kind="snippet") plus the chunks of the first
    `fetch_top` FETCHABLE hits (kind="page"). All are scored together, so a strong snippet can
    outrank a weak page chunk — the snippet is the engine's own summary and is often the fact.
    """
    searched_at = _iso_now()
    to_fetch = [h for h in hits if h.get("url") and not h.get("flag")][: max(0, fetch_top)]
    pages: dict[str, tuple[str, str]] = {}
    if to_fetch:
        # A page still loading at fetch_timeout is left behind (its snippet still competes):
        # one slow site must not spend the whole call's budget. The straggler thread finishes
        # on its own and still fills the fetch cache for next time.
        pool = ThreadPoolExecutor(max_workers=len(to_fetch))
        futs = {pool.submit(fetch_text, h["url"]): h for h in to_fetch}
        done, _late = wait(futs, timeout=fetch_timeout)
        pool.shutdown(wait=False)
        for f in done:
            text = f.exception() is None and f.result()
            if text:
                pages[futs[f]["url"]] = (text, _iso_now())

    cands: list[dict[str, Any]] = []
    for h in hits:
        url = h.get("url") or ""
        published, published_src = dated(h)
        base = {"url": url, "title": h.get("title") or "", "published": published, "published_src": published_src}
        if url in pages:
            text, fetched_at = pages[url]
            chunks = split_spans(text, span_chars)
            cands.extend(
                dict(base, text=chunks[i][:span_chars], kind="page", fetched_at=fetched_at)
                for i in top_by_overlap(query, chunks, MAX_PAGE_CANDIDATES)
            )
        snip = (h.get("snippet") or "").strip()
        if snip:
            cands.append(dict(base, text=snip[:span_chars], kind="snippet", fetched_at=searched_at))

    ranked = "rerank"
    try:
        scores = list(rerank(query, [c["text"] for c in cands])) if cands else []
        if len(scores) != len(cands):
            raise ValueError(f"rerank returned {len(scores)} scores for {len(cands)} docs")
    except Exception:
        ranked = "lexical"
        scores = [lexical_overlap(query, c["text"]) for c in cands]
    for c, s in zip(cands, scores, strict=False):
        c["score"] = round(float(s), 4)

    spans: list[dict[str, Any]] = []
    per_url: dict[str, int] = {}
    for c in sorted(cands, key=lambda c: -c["score"]):
        if per_url.get(c["url"], 0) >= MAX_SPANS_PER_URL:
            continue
        per_url[c["url"]] = per_url.get(c["url"], 0) + 1
        c["id"] = _span_id(c["url"], c["text"])
        spans.append(c)
        if len(spans) >= max(1, k):
            break
    return spans, {"n_fetched": len(pages), "n_candidates": len(cands), "ranked": ranked}
