"""One live smoke per adapter, against the real vendor. Never in CI: set MARKET_PORTS_LIVE=1 to run.

    MARKET_PORTS_LIVE=1 FRED_API_KEY=... TRADIER_TOKEN=... uv run pytest -q packages/market-ports/tests/market_ports_tests/adapters/test_live.py

Each asserts the SHAPE of a fresh answer (rows of the right type, sane values), not its numbers, so
a pass means the vendor still speaks the contract the recorded cases pin. Every smoke sends the
capability's common query, as a fallback chain would. A smoke whose credential is not in the
environment (`FRED_API_KEY`, `TRADIER_TOKEN`) skips.
"""

from __future__ import annotations

import datetime as dt
import os
from typing import Any

import pytest

from market_ports import (
    Bar,
    BarsQuery,
    CalendarEvent,
    Capability,
    ChainSnapshot,
    CorporateAction,
    Expiration,
    FallbackChain,
    FundHolding,
    Instrument,
    InstrumentState,
    InstrumentStatus,
    Observation,
    Provider,
    Quote,
    RateDistribution,
    ReleaseDate,
    SeriesVintage,
)
from market_ports.adapters import atlantafed, cboe, financedatabase, forexfactory, fred, ssga, tradier, yahoo
from market_ports.adapters.forexfactory import covered_week

pytestmark = pytest.mark.skipif(
    os.environ.get("MARKET_PORTS_LIVE") != "1", reason="live vendor smoke: MARKET_PORTS_LIVE=1"
)

NOW = dt.datetime.now(dt.UTC)
TODAY = NOW.date()
SIX_MONTHS = BarsQuery.daily(["AAPL", "VIX", "ZAYO"], TODAY - dt.timedelta(days=183), TODAY)


async def _fetch(provider: Provider, cap: Capability, params: dict[str, Any], **creds: str) -> list[Any]:
    async with provider.bind(credentials=creds or None) as bound:
        return await bound.fetch(cap, params)


async def test_yfinance_daily_and_a_dead_symbol() -> None:
    rows = await _fetch(yahoo.YFINANCE, Capability.BARS_DAILY, SIX_MONTHS.model_dump())
    bars = [r for r in rows if isinstance(r, Bar)]
    assert {b.symbol for b in bars} == {"AAPL", "VIX"} and len(bars) > 200
    assert all(b.trade_date and b.close and b.close > 0 for b in bars)
    assert [(r.symbol, r.state) for r in rows if isinstance(r, InstrumentStatus)] == [
        ("ZAYO", InstrumentState.NOT_FOUND)
    ]


async def test_yfinance_actions() -> None:
    q = {"symbols": ["AAPL"], "start": TODAY - dt.timedelta(days=183), "end": TODAY}
    rows = await _fetch(yahoo.YFINANCE, Capability.CORPORATE_ACTIONS, q)
    assert any(isinstance(r, CorporateAction) and r.symbol == "AAPL" for r in rows)  # a quarterly dividend


async def test_yfinance_intraday() -> None:
    q = {"symbols": ["MSFT"], "start": NOW - dt.timedelta(days=5), "end": NOW, "interval_s": 900}
    rows = await _fetch(yahoo.YFINANCE, Capability.BARS_INTRADAY, q)
    assert rows and all(isinstance(r, Bar) and r.interval_s == 900 and r.trade_date is None for r in rows)


@pytest.mark.skipif(not os.environ.get("FRED_API_KEY"), reason="FRED_API_KEY not set")
async def test_fred_observations_and_vintages() -> None:
    key = os.environ["FRED_API_KEY"]
    q = {"series_ids": ["DGS2"], "start": TODAY - dt.timedelta(days=30), "end": TODAY}
    obs = await _fetch(fred.FRED, Capability.SERIES, q, api_key=key)
    assert obs and all(isinstance(r, Observation) and r.series_id == "DGS2" for r in obs)
    q = {"series_ids": ["CPIAUCSL"], "start": dt.date(2026, 1, 1), "end": TODAY}
    vint = await _fetch(fred.FRED, Capability.SERIES_VINTAGES, q, api_key=key)
    assert vint and all(isinstance(r, SeriesVintage) for r in vint)
    q = {"release_ids": ["10"], "start": TODAY - dt.timedelta(days=60), "end": TODAY + dt.timedelta(days=60)}
    rel = await _fetch(fred.FRED, Capability.RELEASE_DATES, q, api_key=key)
    assert rel and all(isinstance(r, ReleaseDate) and r.release_id == "10" for r in rel)
    assert any(r.release_date >= TODAY for r in rel)  # the schedule ahead is included


async def test_fred_graph_csv() -> None:
    q = {"series_ids": ["DGS2"], "start": TODAY - dt.timedelta(days=30), "end": TODAY}
    rows = await _fetch(fred.FRED_GRAPH, Capability.SERIES, q)
    assert rows and any(r.value is not None for r in rows)


async def test_cboe_vix_family() -> None:
    syms = ["VIX", "VIX9D", "VIX3M", "VIX1D", "VVIX"]
    q = BarsQuery.daily(syms, TODAY - dt.timedelta(days=14), TODAY)
    rows = await _fetch(cboe.CBOE, Capability.BARS_DAILY, q.model_dump())
    assert {r.symbol for r in rows} == set(syms) and all(isinstance(r, Bar) and r.close for r in rows)


async def test_ssga_holdings_weigh_about_a_whole_fund() -> None:
    rows = await _fetch(ssga.SSGA, Capability.INDEX_WEIGHTS, {"fund": "XLU"})
    assert len(rows) > 20 and all(isinstance(r, FundHolding) for r in rows)
    assert 98 < sum(r.weight_pct for r in rows) < 102
    assert (TODAY - rows[0].as_of).days < 10


async def test_forexfactory_week() -> None:
    sunday = TODAY - dt.timedelta(days=(TODAY.weekday() + 1) % 7)
    rows = await _fetch(
        forexfactory.FOREXFACTORY, Capability.ECON_CALENDAR, {"start": sunday, "end": sunday + dt.timedelta(days=7)}
    )
    assert len(rows) > 20 and all(isinstance(r, CalendarEvent) for r in rows)
    assert any(r.impact == "High" for r in rows)
    assert covered_week([{"date": rows[0].ts_event.isoformat()}]) is not None


async def test_atlantafed_recent_distributions() -> None:
    q = {"start": TODAY - dt.timedelta(days=14), "end": TODAY + dt.timedelta(days=1)}
    rows = await _fetch(atlantafed.ATLANTAFED, Capability.RATE_PROBABILITIES, q)
    assert len(rows) > 5 and all(isinstance(r, RateDistribution) for r in rows)
    assert all(r.target_low_bps is not None and r.rate_mean_bps for r in rows)
    # the published buckets cover the bulk of the mass, not the far tails (89-98% on 2026-12-02)
    assert all(r.prob_within_pct is not None and 50 < sum(b.prob_pct for b in r.buckets) <= 101 for r in rows)


@pytest.mark.skipif(not os.environ.get("TRADIER_TOKEN"), reason="TRADIER_TOKEN not set")
async def test_tradier_every_capability_on_the_common_queries() -> None:
    async with tradier.TRADIER.bind(credentials={"token": os.environ["TRADIER_TOKEN"]}) as bound:
        quotes = await bound.fetch(Capability.QUOTES, {"symbols": ["AAPL", "MSFT"]})
        assert {q.symbol for q in quotes if isinstance(q, Quote)} == {"AAPL", "MSFT"}
        expiries = await bound.fetch(Capability.OPTION_EXPIRATIONS, {"symbol": "AAPL"})
        assert expiries and all(isinstance(e, Expiration) for e in expiries)
        (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "AAPL"})
        assert isinstance(snap, ChainSnapshot) and snap.expiry == expiries[0].expiry and snap.quotes
        assert snap.underlying_price_source in {"last", "prev_close"}
        week = BarsQuery.daily(["AAPL"], TODAY - dt.timedelta(days=10), TODAY)
        days = await bound.fetch(Capability.BARS_DAILY, week.model_dump())
        assert days and all(isinstance(b, Bar) and week.contains(b.ts_event) for b in days)
        minutes = {"symbols": ["AAPL"], "start": NOW - dt.timedelta(days=3), "end": NOW, "interval_s": 300}
        bars = await bound.fetch(Capability.BARS_INTRADAY, minutes)
        assert all(isinstance(b, (Bar, InstrumentStatus)) for b in bars)


@pytest.mark.skipif(not os.environ.get("TRADIER_TOKEN"), reason="TRADIER_TOKEN not set")
async def test_one_daily_query_through_tradier_then_yfinance() -> None:
    token = os.environ["TRADIER_TOKEN"]
    async with tradier.TRADIER.bind(credentials={"token": token}) as t, yahoo.YFINANCE.bind() as y:
        week = BarsQuery.daily(["AAPL"], TODAY - dt.timedelta(days=10), TODAY)
        result = await FallbackChain(Capability.BARS_DAILY, [t, y]).fetch(week.model_dump())
    assert result.tier == 0 and result.provider == "tradier"


@pytest.mark.filterwarnings("ignore:The funds database is no longer maintained:FutureWarning")
async def test_financedatabase_one_listed_one_unknown() -> None:
    rows = await _fetch(financedatabase.FINANCEDATABASE, Capability.INSTRUMENTS, {"symbols": ["AAPL", "ZZZQQ"]})
    assert [(r.symbol, r.asset_class.value) for r in rows if isinstance(r, Instrument)] == [("AAPL", "equity")]
    assert [(r.symbol, r.state) for r in rows if isinstance(r, InstrumentStatus)] == [
        ("ZZZQQ", InstrumentState.NOT_FOUND)
    ]
