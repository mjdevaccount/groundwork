"""yfinance's timezone cache, seedable: hand it zones already learned, read back what it probed.

`Ticker.history()` needs a symbol's exchange timezone before it asks for bars, and asks Yahoo for
it (one extra chart request, counted against the budget like any other) unless yfinance's own tz
cache (`yfinance.cache`, a sqlite file in the user cache directory) already holds it. A process
whose cache file does not survive (a fresh container) pays that probe for every symbol again. A
consumer that keeps the zones somewhere durable seeds them here before a fetch and reads back the
zones yfinance learned after it; yfinance still does every lookup, through its own public cache
API.

Keys are YAHOO symbols (yfinance caches by `Ticker.ticker`); `to_yahoo` maps canonical ones.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from market_ports.adapters._util import require_extra

__all__ = ["cached_zones", "seed_zones"]


def _cache() -> Any:
    return require_extra("yfinance.cache", "yfinance").get_tz_cache()


def seed_zones(known: Mapping[str, str], *, evict: Iterable[str] = ()) -> int:
    """Store `known` ({Yahoo symbol: zone}) in yfinance's tz cache; returns how many it now HOLDS.

    Each `evict` key not in `known` is dropped first, so yfinance asks Yahoo for it again. The count is read back, not assumed: yfinance degrades to a no-op cache when it cannot open its
    file (an unwritable home), and a seed that silently landed nowhere would look like one that
    worked.
    """
    cache = _cache()
    for sym in evict:
        if sym not in known:
            cache.store(sym, None)  # yfinance's own delete
    for sym, tz in known.items():
        if cache.lookup(sym) != tz:
            cache.store(sym, tz)
    return sum(1 for sym, tz in known.items() if cache.lookup(sym) == tz)


def cached_zones(vendor_symbols: Iterable[str]) -> dict[str, str]:
    """{Yahoo symbol: zone} for each of `vendor_symbols` yfinance's tz cache holds."""
    cache = _cache()
    out: dict[str, str] = {}
    for sym in vendor_symbols:
        tz = cache.lookup(sym)
        if tz:
            out[sym] = str(tz)
    return out
