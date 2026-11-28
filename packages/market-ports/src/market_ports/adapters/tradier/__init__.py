"""Tradier market data: REST quotes, expirations, chains, timesales and daily history.

Plus the market-events WebSocket stream (extra `ws`).

    from market_ports.adapters.tradier import TRADIER, tradier_provider, SANDBOX_URL

    bound = TRADIER.bind(credentials={"token": token})
    rows = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": expiry})
"""

from market_ports.adapters.tradier.bars import TradierHistory, TradierTimesales
from market_ports.adapters.tradier.plugin import (
    RATES,
    RETRY,
    TRADIER,
    WINDOW_S,
    observe_quota,
    quota_category,
    quota_violation,
    tradier_provider,
)
from market_ports.adapters.tradier.rest import (
    PRODUCTION_URL,
    SANDBOX_URL,
    TradierChain,
    TradierExpirations,
    TradierQuotes,
)
from market_ports.adapters.tradier.stream import STREAM_URL

__all__ = [
    "PRODUCTION_URL",
    "RATES",
    "RETRY",
    "SANDBOX_URL",
    "STREAM_URL",
    "TRADIER",
    "WINDOW_S",
    "TradierChain",
    "TradierExpirations",
    "TradierHistory",
    "TradierQuotes",
    "TradierTimesales",
    "observe_quota",
    "quota_category",
    "quota_violation",
    "tradier_provider",
]
