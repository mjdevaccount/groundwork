"""Fundamentals and earnings end to end: REAL yfinance over a stubbed wire, and the evidence rule.

As `test_yahoo.py`, only curl_cffi's `Session.request` is replaced (the adapter's `MeteredSession`
still sees every request); the bodies are the shapes Yahoo answered when the recorded cases were
taken, trimmed to what yfinance reads.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import curl_cffi.requests as curl
import pytest

from market_ports import (
    BudgetExhausted,
    Capability,
    EarningsEvent,
    EarningsQuery,
    Fundamentals,
    Hooks,
    InstrumentState,
    InstrumentStatus,
    RateLimited,
    Unverified,
    VendorError,
)
from market_ports.adapters.yahoo import YahooEarnings, YahooFundamentals, yfinance_provider
from market_ports.adapters.yahoo.reference import _default_factory, _frame_rows, _plain, earnings_limit
from market_ports.adapters.yahoo.session import ApiAnswer, CallObserver
from market_ports.hooks import AttemptFailedEvent
from market_ports_tests.adapters.yahoo.test_yahoo import CountingBudget
from market_ports_tests.adapters.yahoo.yfwire import Stub

NOW = dt.datetime(2026, 11, 27, 20, 0, tzinfo=dt.UTC)
SUMMARY = {
    "quoteSummary": {
        "result": [
            {
                "quoteType": {"quoteType": "ETF", "symbol": "ABC"},
                "summaryDetail": {
                    "currency": "USD",
                    "dividendYield": {"raw": 1.25, "fmt": "1.25%"},
                    "trailingAnnualDividendYield": {"raw": 0.0119, "fmt": "1.19%"},
                    "fiftyTwoWeekHigh": {"raw": 120.5, "fmt": "120.50"},
                },
                "defaultKeyStatistics": {"sharesOutstanding": {"raw": 1000, "fmt": "1k"}},
            }
        ],
        "error": None,
    }
}
QUOTE = {"quoteResponse": {"result": [{"symbol": "ABC", "regularMarketPrice": 101.5}], "error": None}}
PAGE = (
    "<html><body><table><thead><tr><th>Symbol</th><th>Company</th><th>Earnings Date</th>"
    "<th>EPS Estimate</th><th>Reported EPS</th><th>Surprise (%)</th></tr></thead><tbody>"
    "<tr><td>ABC</td><td>Abc</td><td>January 28, 2027 at 4 PM EST</td><td>2.91</td><td>-</td><td>-</td></tr>"
    "<tr><td>ABC</td><td>Abc</td><td>November 2, 2026 at 4 PM EST</td><td>1.98</td><td>2.10</td><td>5.80</td></tr>"
    "<tr><td>ABC</td><td>Abc</td><td>July 30, 2026 at 4 PM EDT</td><td>1.89</td><td>2.02</td><td>6.74</td></tr>"
    "</tbody></table></body></html>"
)
NOT_FOUND = Stub(404, {"quoteSummary": {"result": None, "error": {"code": "Not Found"}}})


type Route = Callable[[str], Stub]


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> Callable[[Route], list[str]]:
    def install(answer: Route) -> list[str]:
        sent: list[str] = []

        def request(session: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Stub:
            sent.append(url)
            if "getcrumb" in url:
                return Stub(200, "crumb-token")
            return answer(url)

        monkeypatch.setattr(curl.Session, "request", request)
        return sent

    return install


def _yahoo(summary: Stub | None = None, page: Stub | None = None) -> Route:
    summary = summary or Stub(200, SUMMARY)
    page = page or Stub(200, PAGE)

    def answer(url: str) -> Stub:
        if "/quoteSummary/" in url:
            return summary
        if "/v7/finance/quote" in url:
            return Stub(200, QUOTE)
        if "/calendar/earnings" in url:
            return page
        return Stub(404, {"error": "unrouted"})

    return answer


async def _fetch(cap: Capability, params: dict[str, Any], **bind: Any) -> list[Any]:
    async with yfinance_provider().bind(clock=lambda: NOW, **bind) as bound:
        return await bound.fetch(cap, params)


FUND = {"symbols": ["ABC"]}
EARN = {"symbols": ["ABC"], "start": "2026-07-01", "end": "2027-03-01"}


async def test_a_summary_yahoo_answered_is_one_fundamentals_row_with_fractions(route: Any) -> None:
    budget = CountingBudget()
    route(_yahoo())
    (row,) = await _fetch(Capability.FUNDAMENTALS, FUND, budget=budget)
    assert isinstance(row, Fundamentals)
    assert row.instrument_type == "ETF" and row.currency == "USD"
    assert row.dividend_yield == Decimal("0.0125")  # Yahoo's percent, as a fraction
    assert row.trailing_dividend_yield == Decimal("0.0119")
    assert row.price == Decimal("101.5")  # no currentPrice: the regular-market price
    assert row.high_52w == Decimal("120.5") and row.shares_outstanding == 1000
    assert row.market_cap is None and row.pe_forward is None
    assert budget.permits >= 2  # every real request took a permit


async def test_a_summary_answered_404_is_not_found(route: Any) -> None:
    route(_yahoo(summary=NOT_FOUND))
    (status,) = await _fetch(Capability.FUNDAMENTALS, FUND)
    assert isinstance(status, InstrumentStatus) and status.state is InstrumentState.NOT_FOUND


async def test_a_refused_summary_is_a_vendor_error_and_the_hook_hears_it(route: Any) -> None:
    failed: list[AttemptFailedEvent] = []
    route(_yahoo(summary=Stub(503, "<html>Will be right back</html>")))
    with pytest.raises(VendorError) as info:
        await _fetch(Capability.FUNDAMENTALS, FUND, hooks=Hooks(on_attempt_failed=failed.append))
    assert not isinstance(info.value, Unverified) and info.value.status == 503
    assert [e.status for e in failed] == [503]


async def test_a_failed_summary_request_is_unverified(route: Any) -> None:
    def answer(url: str) -> Stub:
        if "/quoteSummary/" in url:
            raise curl.exceptions.ConnectionError("refused")
        return _yahoo()(url)

    route(answer)
    with pytest.raises(Unverified, match="ConnectionError"):
        await _fetch(Capability.FUNDAMENTALS, FUND)


async def test_a_429_is_rate_limited(route: Any) -> None:
    route(lambda _: Stub(429, "Too Many Requests"))
    with pytest.raises(RateLimited):
        await _fetch(Capability.FUNDAMENTALS, FUND)
    with pytest.raises(RateLimited):
        await _fetch(Capability.EARNINGS, EARN)


async def test_a_budget_refusal_is_re_raised(route: Any) -> None:
    route(_yahoo())
    with pytest.raises(BudgetExhausted):
        await _fetch(Capability.FUNDAMENTALS, FUND, budget=CountingBudget(refuse_after=0))
    with pytest.raises(BudgetExhausted):
        await _fetch(Capability.EARNINGS, EARN, budget=CountingBudget(refuse_after=0))


class _Fake:
    """A Ticker stand-in that sends nothing."""

    def __init__(self, info: Any = None, raises: BaseException | None = None) -> None:
        self._info, self._raises = info, raises

    @property
    def info(self) -> Any:
        if self._raises is not None:
            raise self._raises
        return self._info

    def get_earnings_dates(self, limit: int) -> Any:
        return self.info


async def _fake(cap: Capability, params: dict[str, Any], fake: _Fake) -> list[Any]:
    provider = yfinance_provider(ticker=lambda _sym, _session: fake)
    async with provider.bind(clock=lambda: NOW) as bound:
        return await bound.fetch(cap, params)


async def test_an_answer_nobody_saw_yahoo_give_is_unverified() -> None:
    with pytest.raises(Unverified, match="never answered"):
        await _fake(Capability.FUNDAMENTALS, FUND, _Fake(info={"quoteType": "EQUITY"}))
    with pytest.raises(Unverified, match="never answered"):
        await _fake(Capability.EARNINGS, EARN, _Fake(info=None))


async def test_a_bug_after_an_upgrade_propagates() -> None:
    with pytest.raises(TypeError, match="upgrade"):
        await _fake(Capability.FUNDAMENTALS, FUND, _Fake(raises=TypeError("after an upgrade")))


async def test_a_listed_release_page_is_events_inside_the_range(route: Any) -> None:
    route(_yahoo())
    rows = await _fetch(Capability.EARNINGS, EARN)
    assert all(isinstance(r, EarningsEvent) for r in rows)
    assert [r.event_date for r in rows] == [dt.date(2027, 1, 28), dt.date(2026, 11, 2), dt.date(2026, 7, 30)]
    assert rows[0].eps_reported is None and rows[0].ts_event == dt.datetime(2027, 1, 28, 21, tzinfo=dt.UTC)
    assert rows[1].eps_reported == Decimal("2.1") and rows[1].surprise_pct == Decimal("5.8")


async def test_the_release_page_is_asked_again_not_served_from_yfinance_s_process_memo(route: Any) -> None:
    sent = route(_yahoo())
    await _fetch(Capability.EARNINGS, EARN)
    await _fetch(Capability.EARNINGS, EARN)
    assert sum("/calendar/earnings" in u for u in sent) == 2


async def test_a_page_with_no_table_is_no_data_and_a_404_is_not_found(route: Any) -> None:
    route(_yahoo(page=Stub(200, "<html><body>no events</body></html>")))
    (status,) = await _fetch(Capability.EARNINGS, EARN)
    assert isinstance(status, InstrumentStatus) and status.state is InstrumentState.NO_DATA
    route(_yahoo(page=Stub(404, "<html>gone</html>")))
    (status,) = await _fetch(Capability.EARNINGS, EARN)
    assert isinstance(status, InstrumentStatus) and status.state is InstrumentState.NOT_FOUND


def test_the_page_reaches_back_to_start_and_never_past_yahoo_s_cap() -> None:
    today = dt.date(2026, 11, 27)
    near = EarningsQuery(symbols=("ABC",), start=dt.date(2026, 7, 1), end=dt.date(2027, 3, 1))
    far = EarningsQuery(symbols=("ABC",), start=dt.date(1990, 1, 1), end=dt.date(2027, 3, 1))
    ahead = EarningsQuery(symbols=("ABC",), start=dt.date(2027, 1, 1), end=dt.date(2027, 3, 1))
    assert earnings_limit(near, today) == 7
    assert earnings_limit(far, today) == 100
    assert earnings_limit(ahead, today) == 5
    assert near.contains(dt.date(2026, 7, 1)) and not near.contains(dt.date(2027, 3, 1))
    with pytest.raises(ValueError, match="after"):
        EarningsQuery(symbols=("ABC",), start=dt.date(2027, 1, 1), end=dt.date(2027, 1, 1))


def test_cells_and_frames_are_plain_json() -> None:
    import numpy as np
    import pandas as pd

    assert _plain(np.float64("nan")) is None and _plain(np.int64(3)) == 3 and _plain("x") == "x"
    assert _frame_rows(None) == [] and _frame_rows(pd.DataFrame()) == []
    idx = pd.DatetimeIndex([pd.Timestamp("2027-01-28 16:00", tz="America/New_York")])
    frame = pd.DataFrame({"EPS Estimate": [2.91], "Reported EPS": [np.nan]}, index=idx)
    assert _frame_rows(frame) == [{"t": "2027-01-28T16:00:00-05:00", "EPS Estimate": 2.91, "Reported EPS": None}]
    assert type(_default_factory("ABC", None)).__name__ == "Ticker"


def test_the_observer_records_only_the_endpoints_it_knows() -> None:
    obs = CallObserver()
    obs.answered("https://query2.finance.yahoo.com/v10/finance/quoteSummary/ABC", {}, Stub(200, {}))
    obs.answered("https://finance.yahoo.com/calendar/earnings?symbol=ABC", {}, Stub(404, "x"))
    obs.answered("https://fc.yahoo.com/", {}, Stub(200, "cookie"))
    assert obs.api == [ApiAnswer("quoteSummary", 200), ApiAnswer("earnings", 404)]
    assert obs.api[0].ok and not obs.api[1].ok and obs.answers == []


def test_the_provider_serves_both_capabilities() -> None:
    p = yfinance_provider()
    assert isinstance(p.fetcher(Capability.FUNDAMENTALS), YahooFundamentals)
    assert isinstance(p.fetcher(Capability.EARNINGS), YahooEarnings)
