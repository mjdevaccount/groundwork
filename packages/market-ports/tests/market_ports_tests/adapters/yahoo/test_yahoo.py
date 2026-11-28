"""The yfinance adapter end to end: REAL yfinance over a replayed (or dead) wire, and the evidence rule.

yfinance 1.8 swallows a failed request inside `history()` and returns an empty frame, so the
adapter reads the wire (`session.py`). These tests run the real `yfinance.Ticker` and stub only
curl_cffi's `Session.request` under the adapter's `MeteredSession`, with Yahoo's chart answers
recorded 2026-11-11 (`wire/chart.json`); the dead-proxy test stubs nothing at all.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import threading
import time
from decimal import Decimal
from typing import Any

import curl_cffi.requests as curl
import pytest
import yfinance as yf
from yfinance.data import YfData

from market_ports import (
    AllTiersFailed,
    Bar,
    BarsQuery,
    BudgetExhausted,
    Capability,
    FallbackChain,
    Hooks,
    InstrumentState,
    InstrumentStatus,
    QuotaEvent,
    RateLimited,
    Unverified,
    VendorError,
)
from market_ports.adapters.yahoo import YAHOO_ALIASES, YFINANCE, fetchers, from_yahoo, to_yahoo, yfinance_provider
from market_ports.adapters.yahoo.fetchers import _default_factory
from market_ports.adapters.yahoo.payload import frame_payload
from market_ports.adapters.yahoo.session import Answer
from market_ports.hooks import AttemptFailedEvent
from market_ports.models import Adjustment
from market_ports_tests.adapters.yahoo.yfwire import NOW, WEEK, WIRE, Stub, fresh_week, recorded


class CountingBudget:
    """A `Budget` that grants every permit and counts them."""

    def __init__(self, refuse_after: int | None = None) -> None:
        self.permits = 0
        self.refuse_after = refuse_after

    async def acquire(self, weight: int = 1) -> float:
        if self.refuse_after is not None and self.permits >= self.refuse_after:
            raise BudgetExhausted("yfinance budget")
        self.permits += weight
        return 0.0

    def observe(self, event: QuotaEvent) -> None:
        pass


async def _fetch(provider: Any, query: BarsQuery, **bind: Any) -> Any:
    async with provider.bind(clock=lambda: NOW, **bind) as bound:
        return await bound.fetch(Capability.BARS_DAILY, query.model_dump())


async def test_recorded_bars_come_back_split_adjusted_and_every_real_request_takes_a_permit(wire: Any) -> None:
    w = wire(recorded("week"))
    budget = CountingBudget()
    rows = await _fetch(yfinance_provider(), WEEK, budget=budget)
    assert [type(r) for r in rows] == [Bar] * 5
    assert {r.adjustment for r in rows} == {Adjustment.SPLIT} and rows[0].adj_close is not None
    assert budget.permits == len(w.sent) >= 1  # one permit per request yfinance SENT


async def test_auto_adjust_is_a_bind_time_basis(wire: Any) -> None:
    wire(recorded("week"))
    rows = await _fetch(yfinance_provider(auto_adjust=True), WEEK)
    assert {r.adjustment for r in rows} == {Adjustment.SPLIT_DIV} and rows[0].adj_close is None
    assert yfinance_provider(auto_adjust=True).bind().basis(Capability.BARS_DAILY) is Adjustment.SPLIT_DIV


# -- acceptance 14: three-valued empty, both directions ----------------------------------------


async def test_a_genuine_empty_window_yahoo_answered_is_no_data_and_the_chain_says_empty(wire: Any) -> None:
    wire(recorded("weekend"))
    (status,) = await _fetch(yfinance_provider(), fresh_week(["AAPL"]))
    assert isinstance(status, InstrumentStatus) and status.state is InstrumentState.NO_DATA
    with pytest.raises(AllTiersFailed) as info:
        await FallbackChain(Capability.BARS_DAILY, [yfinance_provider().bind()]).fetch(
            fresh_week(["AAPL"]).model_dump()
        )
    assert info.value.verdict == "empty"


async def test_an_unknown_symbol_yahoo_answered_404_is_not_found(wire: Any) -> None:
    wire(recorded("unknown"))
    (status,) = await _fetch(yfinance_provider(), fresh_week(["ZZZZQX"]))
    assert status.state is InstrumentState.NOT_FOUND


async def test_a_dead_transport_is_unverified_not_not_found_and_the_chain_says_blind() -> None:
    failed: list[AttemptFailedEvent] = []
    dead = yfinance_provider(proxy="http://127.0.0.1:9")
    with pytest.raises(Unverified, match="request failed"):
        await _fetch(dead, fresh_week(["MSFT"]), hooks=Hooks(on_attempt_failed=failed.append))
    assert failed and all(e.status is None for e in failed)
    with pytest.raises(AllTiersFailed) as info:
        await FallbackChain(Capability.BARS_DAILY, [dead.bind()]).fetch(fresh_week(["MSFT"]).model_dump())
    assert info.value.verdict == "blind"


@pytest.mark.parametrize("hide", [True, False])
async def test_the_consumer_s_hide_exceptions_flag_changes_neither_verdict(hide: bool, wire: Any) -> None:
    yf.config.debug.hide_exceptions = hide
    try:
        await _both_verdicts(wire)
    finally:
        yf.config.debug.hide_exceptions = True


async def _both_verdicts(wire: Any) -> None:
    wire(recorded("weekend"))
    (status,) = await _fetch(yfinance_provider(), fresh_week(["AAPL"]))
    assert status.state is InstrumentState.NO_DATA  # YFPricesMissingError raised, still no_data

    def refuse(_: dict[str, Any]) -> Stub:
        raise curl.exceptions.ConnectionError("refused")

    wire(refuse)
    with pytest.raises(Unverified):
        await _fetch(yfinance_provider(), fresh_week(["AAPL"]))


async def test_a_probe_answered_but_the_bars_request_failed_is_still_blind(wire: Any) -> None:
    def chart(params: dict[str, Any]) -> Stub:
        if "period1" not in params:
            return Stub(WIRE["week"]["status"], WIRE["week"]["body"])  # the timezone probe
        raise curl.exceptions.Timeout("read timeout")

    wire(chart)
    with pytest.raises(Unverified, match="Timeout"):
        await _fetch(yfinance_provider(), fresh_week(["NEWTZ"]))


@pytest.mark.parametrize(
    ("stub", "status"),
    [(Stub(503, "<html>Will be right back</html>"), 503), (Stub(200, "<html>consent</html>"), 200)],
)
async def test_a_refusal_or_a_body_that_is_not_chart_json_is_a_vendor_error(stub: Stub, status: int, wire: Any) -> None:
    wire(lambda _: stub)
    with pytest.raises(VendorError) as info:
        await _fetch(yfinance_provider(), fresh_week(["AAPL"]))
    assert not isinstance(info.value, Unverified) and info.value.status == status


async def test_a_429_is_rate_limited(wire: Any) -> None:
    wire(lambda _: Stub(429, "Too Many Requests"))
    with pytest.raises(RateLimited) as info:
        await _fetch(yfinance_provider(), fresh_week(["AAPL"]))
    assert info.value.status == 429


async def test_a_budget_refusal_inside_yfinance_is_re_raised_not_swallowed(wire: Any) -> None:
    wire(recorded("week"))
    with pytest.raises(BudgetExhausted):
        await _fetch(yfinance_provider(), fresh_week(["AAPL"]), budget=CountingBudget(refuse_after=0))


async def test_a_bug_after_an_upgrade_propagates_rather_than_falling_through() -> None:
    class Broken:
        def history(self, **_: Any) -> Any:
            raise TypeError("history() got an unexpected keyword argument")

    with pytest.raises(TypeError):
        await _fetch(yfinance_provider(ticker=lambda *_: Broken()), fresh_week(["AAPL"]))


async def test_a_dead_transport_for_a_symbol_with_no_cached_timezone_is_unverified_not_a_type_error() -> None:
    """With no timezone cached, yfinance 1.8 resolves it through `Ticker.info`, which a dead wire
    leaves None, and `get_history_metadata` raises TypeError (`k in None`). The test above passes
    only once an earlier test cached its symbol's zone; a symbol no test has asked for has none."""
    with pytest.raises(Unverified, match="request failed"):
        await _fetch(yfinance_provider(proxy="http://127.0.0.1:9"), fresh_week(["NOZONEQX"]))


async def test_a_metadata_failure_no_failed_request_explains_still_propagates() -> None:
    import pandas as pd

    class NoMeta:
        def history(self, **_: Any) -> Any:
            return pd.DataFrame()

        def get_history_metadata(self) -> Any:
            raise TypeError("a bug, not the wire")

    with pytest.raises(TypeError, match="not the wire"):
        await _fetch(yfinance_provider(ticker=lambda *_: NoMeta()), fresh_week(["AAPL"]))


# -- intervals and Yahoo's reach (live-checked 2026-11-11: 1m = last 30 days, 8 days a request) -


@pytest.mark.parametrize(
    ("cap", "interval_s"),
    [(Capability.BARS_DAILY, 60), (Capability.BARS_INTRADAY, 86400), (Capability.BARS_INTRADAY, 600)],
)
async def test_an_interval_the_capability_does_not_serve_is_refused(cap: Capability, interval_s: int) -> None:
    end = NOW.replace(hour=0) if interval_s == 86400 else NOW
    q = BarsQuery(symbols=("AAPL",), start=end - dt.timedelta(days=1), end=end, interval_s=interval_s)
    async with yfinance_provider(ticker=lambda *_: pytest.fail("no request")).bind(clock=lambda: NOW) as b:
        with pytest.raises(VendorError, match="not served here"):
            await b.fetch(cap, q.model_dump())


def test_frame_payload_and_the_default_factory() -> None:
    assert frame_payload("A", "A", [None], None) == {"symbol": "A", "vendor_symbol": "A", "meta": {}, "rows": []}
    t = _default_factory("^VIX", None)
    assert type(t).__name__ == "Ticker" and t.ticker == "^VIX"


def test_answers_are_evidence_only_from_chart_json() -> None:
    assert Answer(window=True, status=200, chart=True).evidence
    assert Answer(window=False, status=404, chart=True).evidence  # the probe says: no such symbol
    assert not Answer(window=False, status=200, chart=True).evidence  # the probe says nothing of the window
    assert not Answer(window=True, status=200, chart=False).evidence and Answer(True, 200, False).bad


def test_the_alias_map_is_one_table_both_ways() -> None:
    assert len(YAHOO_ALIASES) == 15
    assert len(set(YAHOO_ALIASES.values())) == 15
    for canonical, vendor in YAHOO_ALIASES.items():
        assert to_yahoo(canonical.lower()) == vendor
        assert from_yahoo(vendor) == canonical
    assert to_yahoo(" vod.l ") == "VOD.L" and from_yahoo("6324.T") == "6324.T"


def test_the_registered_provider() -> None:
    assert YFINANCE.name == "yfinance" and YFINANCE.credential_names == ()
    assert set(YFINANCE.has) == {
        Capability.BARS_DAILY,
        Capability.BARS_INTRADAY,
        Capability.CORPORATE_ACTIONS,
        Capability.FUNDAMENTALS,
        Capability.EARNINGS,
    }
    assert YFINANCE.bind().basis(Capability.BARS_DAILY) is Adjustment.SPLIT


def test_decimal_cells_survive_the_payload() -> None:
    import pandas as pd

    frame = pd.DataFrame(
        {"Open": [1.5], "High": [2.0], "Low": [1.0], "Close": [1.25], "Volume": [10]},
        index=pd.DatetimeIndex([pd.Timestamp("2026-11-06")]).tz_localize("America/New_York"),
    )
    out = frame_payload("A", "A", [frame], {"instrumentType": "EQUITY", "x": 1})
    assert out["meta"] == {"instrumentType": "EQUITY"}
    assert out["rows"][0] == {
        "t": "2026-11-06T00:00:00-05:00",
        "Open": Decimal("1.5"),
        "High": Decimal("2.0"),
        "Low": Decimal("1.0"),
        "Close": Decimal("1.25"),
        "Volume": 10,
    }


async def test_yfinance_s_own_session_cookie_and_crumb_are_back_after_every_call(
    wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Ticker(session=)` swaps yfinance's process-wide session; the adapter swaps it back.

    During the call yfinance runs on the adapter's metered session; after it, the process's other
    yfinance users find the session and crumb they had, call after call.
    """
    during: list[str] = []

    def chart(params: dict[str, Any]) -> Stub:
        during.append(type(YfData()._session).__name__)
        return recorded("week")(params)

    wire(chart)
    shared = YfData()
    theirs = shared._session
    monkeypatch.setattr(shared, "_crumb", "their-crumb")
    provider = yfinance_provider()
    async with provider.bind(clock=lambda: NOW) as bound:
        for _ in range(2):
            await bound.fetch(Capability.BARS_DAILY, WEEK.model_dump())
            assert YfData()._session is theirs and YfData()._crumb == "their-crumb"
    assert during and set(during) == {"MeteredSession"}


class _CountingLock:
    """A stand-in for `YF_LOCK` that records how many threads were at it at once."""

    def __init__(self) -> None:
        self._lock, self._meta = threading.Lock(), threading.Lock()
        self.at, self.peak = 0, 0

    def __enter__(self) -> None:
        with self._meta:
            self.at += 1
            self.peak = max(self.peak, self.at)
        self._lock.acquire()

    def __exit__(self, *_: object) -> None:
        self._lock.release()
        with self._meta:
            self.at -= 1


async def test_concurrent_calls_queue_on_the_loop_not_on_pinned_worker_threads(
    wire: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calls waiting their turn hold no executor thread: at most one thread is ever at YF_LOCK."""

    def slow(params: dict[str, Any]) -> Stub:
        time.sleep(0.05)
        return recorded("week")(params)

    wire(slow)
    lock = _CountingLock()
    monkeypatch.setattr(fetchers, "YF_LOCK", lock)
    async with yfinance_provider().bind(clock=lambda: NOW) as bound:
        results = await asyncio.gather(*(bound.fetch(Capability.BARS_DAILY, WEEK.model_dump()) for _ in range(4)))
    assert [len(r) for r in results] == [5, 5, 5, 5]
    assert lock.peak == 1
