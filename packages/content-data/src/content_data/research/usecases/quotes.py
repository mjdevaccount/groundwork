"""quotes -- a research loop's `get_quote` tool: exact current prices, never a search snippet's.

Without a price source, "what is X at" goes through web search and comes back with whatever number
a news snippet held -- stale, rounded, often days old. The line format below is what a consumer's
model is tuned on, so tests pin it.

Fail-open like every tool here: a symbol that errors becomes a line telling the model to fall back
to web search, never a wrong number. Every ask is ledgered (kind=quote, provider=yahoo, lane=symbol),
a cache hit included: the ledger answers how much is USED, and a burst the cache absorbs is part of that.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from content_data.research.usecases.ports import Ledger

MAX_SYMBOLS = 8
CACHE_TTL_S = 30.0  # dedups repeat asks inside one research loop
_CACHE_MAX = 256  # a session cache: past this, the oldest half goes
_SYMBOL = re.compile(r"^[\^A-Z0-9.\-=]{1,15}$")

#: symbol -> the chart endpoint's `meta`; raises on failure (adapters/yahoo_chart.YahooChart.meta).
MetaFetch = Callable[[str], dict[str, Any]]


def quote_line(sym: str, m: dict[str, Any]) -> str:
    """One symbol's line from its chart `meta`. Pure."""
    px = m.get("regularMarketPrice")
    if px is None:
        return f"{sym}: no price returned - check the ticker symbol"
    parts = [f"{m.get('symbol') or sym} ({m.get('exchangeName') or '?'}): {px} {m.get('currency') or ''}"]
    prev = m.get("chartPreviousClose") or m.get("previousClose")
    if prev:
        chg = px - prev
        # %+.2f, not %+.4g: %g drops cents on 4-digit moves and goes scientific past 5 digits,
        # while the system prompt orders the model never to round a number.
        parts.append(f"prev close {prev}, change {chg:+.2f} ({chg / prev * 100:+.2f}%)")
    for label, key in (
        ("open", "regularMarketOpen"),
        ("day high", "regularMarketDayHigh"),
        ("day low", "regularMarketDayLow"),
        ("volume", "regularMarketVolume"),
    ):
        if m.get(key) is not None:
            parts.append(f"{label} {m[key]}")
    ts = m.get("regularMarketTime")
    if ts:
        parts.append("as of {} UTC".format(time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts))))
    return "; ".join(parts)


class Quotes:
    def __init__(self, fetch: MetaFetch, ledger: Ledger):
        self.fetch = fetch
        self.ledger = ledger
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def one(self, sym: str) -> str:
        now = time.time()
        with self._lock:
            hit = self._cache.get(sym)
            if hit and now - hit[0] < CACHE_TTL_S:
                self.ledger.write("quote", "yahoo", lane=sym, cache_hit=True, latency_ms=0)
                return hit[1]
        try:
            meta = self.fetch(sym)
        except Exception as exc:  # fail-open: the model is told to use web search for this one
            self.ledger.write("quote", "yahoo", lane=sym, error=exc, latency_ms=int((time.time() - now) * 1000))
            return f"{sym}: quote unavailable ({type(exc).__name__}) - try web_search for this one"
        self.ledger.write("quote", "yahoo", lane=sym, n_results=1, latency_ms=int((time.time() - now) * 1000))
        line = quote_line(sym, meta)
        if meta.get("regularMarketPrice") is not None:
            with self._lock:
                self._cache[sym] = (now, line)
                if len(self._cache) > _CACHE_MAX:
                    for k in list(self._cache)[: _CACHE_MAX // 2]:
                        self._cache.pop(k, None)
        return line

    def get(self, symbols: str) -> str:
        """Live quotes for up to MAX_SYMBOLS tickers (comma/space separated), fetched concurrently."""
        syms = [s.strip().upper() for s in re.split(r"[,\s]+", str(symbols or "")) if s.strip()]
        syms = [s for s in syms if _SYMBOL.match(s)][:MAX_SYMBOLS]
        if not syms:
            return "no valid ticker symbols provided"
        if len(syms) == 1:
            return self.one(syms[0])
        with ThreadPoolExecutor(max_workers=min(4, len(syms))) as ex:
            return "\n".join(ex.map(self.one, syms))
