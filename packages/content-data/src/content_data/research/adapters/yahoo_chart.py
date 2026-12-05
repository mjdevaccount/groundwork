"""YahooChart -- the live-quote client: Yahoo's keyless v8 chart endpoint, `meta` only.

WHERE only: which symbols to ask for, the 30 s cache, the ledger row and the line the model reads
are `research.usecases.quotes` (this is its `MetaFetch`). One ~200 ms GET of the chart endpoint's
`meta` (regular-market price, previous close, session OHLC, as-of stamp); v7/finance/quote is
crumb-gated (401), v8 is not. Counted as client `yahoo_chart`.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

import httpx

from platform_kit.http import RequestCounter, sync_client

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1d&interval=1d"
TIMEOUT_S = 10.0
_HEADERS = {"User-Agent": "Mozilla/5.0"}


class YahooChart:
    def __init__(self, *, counter: RequestCounter, inner: httpx.BaseTransport | None = None):
        self._http = sync_client(
            label="yahoo_chart", counter=counter, timeout_s=TIMEOUT_S, headers=_HEADERS, inner=inner
        )

    def meta(self, symbol: str) -> dict[str, Any]:
        """The chart's `meta` object for `symbol`. Raises on transport / status / body failure: the
        caller ledgers it and tells the model to fall back to web search."""
        r = self._http.get(CHART_URL.format(sym=urllib.parse.quote(symbol)))
        r.raise_for_status()
        meta = r.json()["chart"]["result"][0]["meta"]
        if not isinstance(meta, dict):
            raise ValueError(f"yahoo chart meta is a {type(meta).__name__}, not an object")
        return meta
