"""SearXNG -- the research service's one search provider: GET /search (JSON) and GET /config.

WHERE only: what to ask and what the answer means (lanes, recency, rerank, the ledger) is
`research.usecases.search`; which lanes exist is `research.domain.lanes` over the registry this
client reads. Every request carries `X-Forwarded-For: 127.0.0.1`: SearXNG rate-limits by client
address, and the service is its one trusted caller on loopback (keeping that relay closed off
loopback is the consumer's bind rule). Counted as client `searxng`.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import structlog

from content_data.research.domain.lanes import TTL_S, parse_config
from platform_kit.http import RequestCounter, sync_client

log: Any = structlog.get_logger("searxng")

#: Per-request timeout: a SearXNG fan-out waits on its slowest engine.
SEARCH_TIMEOUT_S = 25.0
CONFIG_TIMEOUT_S = 10.0
_HEADERS = {"X-Forwarded-For": "127.0.0.1"}

Registry = tuple[frozenset[str], frozenset[str]]


class Searx:
    def __init__(self, search_url: str, *, counter: RequestCounter, inner: httpx.BaseTransport | None = None):
        self.search_url = search_url
        self._http = sync_client(
            label="searxng", counter=counter, timeout_s=SEARCH_TIMEOUT_S, headers=_HEADERS, inner=inner
        )
        self._registry: Registry | None = None
        self._registry_at = 0.0

    def search(
        self, query: str, *, recency: str | None = None, category: str | None = None, engines: list[str] | None = None
    ) -> dict[str, Any]:
        """The raw /search JSON document. Raises on transport / status / body failure: the caller
        ledgers the failure, so it must see it. `category` and `engines` arrive RESOLVED."""
        params: dict[str, str] = {"q": query, "format": "json"}
        if recency:
            params["time_range"] = recency
        if category:
            params["categories"] = category
        if engines:
            params["engines"] = ",".join(engines)
        r = self._http.get(self.search_url, params=params)
        r.raise_for_status()
        doc = r.json()
        if not isinstance(doc, dict):
            raise ValueError(f"searxng answered a {type(doc).__name__}, not a JSON object")
        return doc

    def registry(self, now: float | None = None) -> Registry | None:
        """(categories, engine names) the running SearXNG loads, cached TTL_S. A failed read keeps
        the last good value (logged); None means it has never been read."""
        now = time.time() if now is None else now
        if self._registry is not None and now - self._registry_at < TTL_S:
            return self._registry
        url = self.search_url.rsplit("/", 1)[0] + "/config"
        try:
            r = self._http.get(url, timeout=CONFIG_TIMEOUT_S)
            r.raise_for_status()
            self._registry, self._registry_at = parse_config(r.json()), now
        except Exception as exc:  # reported; the last good value is kept
            log.warning("searxng_registry_read_failed", err=repr(exc))
        return self._registry
