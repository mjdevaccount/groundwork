"""ONE `BarsQuery` through chains of vendors with different native parameters (both directions).

Cboe takes a symbol and returns a whole file; Tradier takes inclusive session dates; yfinance
takes a period and an interval string. Each converts the common half-open query at its own edge,
so the same parameters reach every tier: when tier 0 fails, tier 1 serves, and when tier 0
answers, tier 1 is never asked. yfinance runs for real over Yahoo's recorded chart answer.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from market_ports import Adjustment, Bar, Capability, ChainMisconfigured, FallbackChain, Provider
from market_ports.adapters.cboe import CBOE
from market_ports.adapters.tradier import TRADIER
from market_ports.adapters.yahoo import YFINANCE
from market_ports.http import NO_RETRY
from market_ports.testing import replay_client
from market_ports_tests.adapters.yahoo.yfwire import NOW, WEEK, recorded

CBOE_FILE = ("GET", "/api/global/us_indices/daily_prices/AAPL_History.csv")
CBOE_CSV = "DATE,OPEN,HIGH,LOW,CLOSE\n" + "".join(f"11/0{d}/2026,100.0,101.0,99.0,100.5\n" for d in range(2, 7))
TRADIER_HISTORY = ("GET", "/v1/markets/history")
TRADIER_DAYS = {
    "history": {"day": [{"date": f"2026-11-0{d}", "open": 1, "high": 2, "low": 1, "close": 2} for d in range(2, 7)]}
}
QUOTA = httpx.Response(400, text="Quota Violation", headers={"X-Ratelimit-Expiry": "0"})


def _tier0(provider: Provider, answer: object) -> Any:
    client, _ = replay_client({CBOE_FILE if provider is CBOE else TRADIER_HISTORY: answer})
    creds = {"token": "test-token-not-real"} if provider is TRADIER else None
    return provider.bind(credentials=creds, client=client, retry=NO_RETRY, clock=lambda: NOW)


def _chain(provider: Provider, answer: object, **kw: Any) -> FallbackChain:
    return FallbackChain(Capability.BARS_DAILY, [_tier0(provider, answer), YFINANCE.bind(clock=lambda: NOW)], **kw)


@pytest.mark.parametrize(
    ("provider", "broken", "mixed"),
    [
        (CBOE, httpx.Response(503), "per_source"),  # RAW then SPLIT: two bases, keyed by source
        (TRADIER, QUOTA, "refuse"),  # SPLIT then SPLIT: one basis, the default chain
    ],
    ids=["cboe-then-yfinance", "tradier-then-yfinance"],
)
async def test_tier_1_serves_the_same_query_when_tier_0_fails(
    provider: Provider, broken: object, mixed: Any, wire: Any
) -> None:
    w = wire(recorded("week"))
    result = await _chain(provider, broken, mixed_basis=mixed).fetch(WEEK.model_dump())
    assert (result.tier, result.provider) == (1, "yfinance")
    reason = "vendor" if provider is CBOE else "rate_limited"
    assert [(f.provider, f.reason) for f in result.failures] == [(provider.name, reason)]
    assert [r.trade_date.day for r in result.rows if isinstance(r, Bar)] == [2, 3, 4, 5, 6]
    assert w.sent, "yfinance answered over the wire"


@pytest.mark.parametrize(
    ("provider", "answer", "mixed", "basis"),
    [
        (CBOE, httpx.Response(200, text=CBOE_CSV), "per_source", Adjustment.RAW),
        (TRADIER, TRADIER_DAYS, "refuse", Adjustment.SPLIT),
    ],
    ids=["cboe-answers", "tradier-answers"],
)
async def test_tier_0_serves_and_tier_1_is_never_asked(
    provider: Provider, answer: object, mixed: Any, basis: Adjustment, wire: Any
) -> None:
    w = wire(lambda _: pytest.fail("yfinance must not be asked"))
    result = await _chain(provider, answer, mixed_basis=mixed).fetch(WEEK.model_dump())
    assert (result.tier, result.provider, tuple(result.failures)) == (0, provider.name, ())
    bars = [r for r in result.rows if isinstance(r, Bar)]
    assert [b.trade_date.day for b in bars if b.trade_date] == [2, 3, 4, 5, 6]
    assert {b.adjustment for b in bars} == {basis}
    assert w.sent == []


def test_a_raw_tier_before_a_split_tier_is_refused_unless_keyed_per_source() -> None:
    with pytest.raises(ChainMisconfigured, match="basis"):
        _chain(CBOE, httpx.Response(503))
    assert _chain(CBOE, httpx.Response(503), mixed_basis="per_source")
