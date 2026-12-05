"""crawl4ai -- the research service's JS-rendering page fetch (POST /md, 'fit' = boilerplate-stripped).

The FIRST fetch tier; `web_page.WebPage` is the fallback. Returns the full cleaned markdown (the
caller chunks, reranks and caches it by URL) or None when the page is too thin or the call failed,
so the fallback runs. crawl4ai >=0.9 wants a bearer; an empty token sends none. Counted as client
`crawl4ai`.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from content_data.research.domain.chunking import FETCH_HARD_CAP, clean_page
from platform_kit.http import RequestCounter, bearer, sync_client

log: Any = structlog.get_logger("crawl4ai")

TIMEOUT_S = 20.0
MIN_CHARS = 200  # thinner than this is a render failure, not a page -> fall back


class Crawl4ai:
    def __init__(
        self, md_url: str, token: str = "", *, counter: RequestCounter, inner: httpx.BaseTransport | None = None
    ):
        self.md_url = md_url
        self._http = sync_client(
            label="crawl4ai", counter=counter, timeout_s=TIMEOUT_S, headers=bearer(token), inner=inner
        )

    def fetch(self, url: str) -> str | None:
        try:
            r = self._http.post(self.md_url, json={"url": url, "f": "fit"})
            r.raise_for_status()
            text = clean_page(r.json().get("markdown") or "")
        except Exception as exc:  # any failure -> the plain fallback runs; the ledger names the tier
            log.info("crawl4ai_fetch_failed", url=url[:90], err=repr(exc)[:200])
            return None
        return text[:FETCH_HARD_CAP] if len(text) > MIN_CHARS else None
