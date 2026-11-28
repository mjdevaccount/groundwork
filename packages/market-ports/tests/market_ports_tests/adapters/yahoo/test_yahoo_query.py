"""Yahoo's reach per interval, `1m` paging, and the partial-bar flag: pure functions, pinned at the boundary.

The numbers were checked live on 2026-11-11 against yfinance 1.8 and Yahoo: a `1m` window
starting 29.5 days back was served; 30.2 days back Yahoo answered "The requested range must be
within the last 30 days"; an 8-day `1m` window was served and a 9-day one refused ("Only 8 days
worth of 1m granularity data are allowed to be fetched per request").
"""

from __future__ import annotations

import datetime as dt
import itertools
from typing import Any

import pytest

from market_ports import BarsQuery
from market_ports.adapters.yahoo import YahooBars
from market_ports.adapters.yahoo.fetchers import Options
from market_ports.adapters.yahoo.payload import bar_rows
from market_ports.adapters.yahoo.query import INTRADAY_REACH, MAX_1M_SPAN, PLAN_GRACE, spans
from market_ports.fetcher import Receipt
from market_ports.incremental import plan_window, reach_for
from market_ports.models import Adjustment

NOW = dt.datetime(2026, 11, 11, 15, 0, tzinfo=dt.UTC)


def _q(start: dt.datetime, end: dt.datetime, interval_s: int = 60) -> BarsQuery:
    return BarsQuery(symbols=("AAPL",), start=start, end=end, interval_s=interval_s)


def test_the_1m_reach_and_span_sit_inside_yahoo_s_live_limits() -> None:
    assert INTRADAY_REACH[60] == dt.timedelta(days=29) < dt.timedelta(days=30)
    assert MAX_1M_SPAN == dt.timedelta(days=7) < dt.timedelta(days=8)


@pytest.mark.parametrize(("interval_s", "days"), [(60, 29), (300, 59), (5400, 59), (3600, 729)])
def test_a_start_at_the_reach_less_the_plan_grace_is_asked_and_one_microsecond_older_is_refused(
    interval_s: int, days: int
) -> None:
    assert spans(_q(NOW - dt.timedelta(days=days), NOW, interval_s), NOW)
    edge = NOW - dt.timedelta(days=days) - PLAN_GRACE
    assert spans(_q(edge, edge + dt.timedelta(hours=1), interval_s), NOW)
    with pytest.raises(ValueError, match=f"reach back {days} days"):
        spans(_q(edge - dt.timedelta(microseconds=1), edge + dt.timedelta(hours=1), interval_s), NOW)


def test_the_bars_fetcher_publishes_the_reach_it_enforces() -> None:
    assert YahooBars.reach is INTRADAY_REACH
    assert reach_for(YahooBars.reach, 86400) is None  # session bars: no limit
    assert dt.timedelta(days=1) > PLAN_GRACE  # inside the day of slack each reach keeps


@pytest.mark.parametrize("interval_s", sorted(INTRADAY_REACH))
def test_a_window_planned_at_the_reach_floor_is_served_after_planning(interval_s: int) -> None:
    bars = YahooBars(Options(), daily=False)
    window = plan_window(newest=None, now=NOW, overlap=dt.timedelta(days=1), reach=reach_for(bars.reach, interval_s))
    assert window.clamped and window.start is not None
    later = NOW + dt.timedelta(minutes=30)  # planned, then fetched half an hour on
    assert spans(_q(window.start, later, interval_s), later)


def test_a_long_1m_range_is_split_into_spans_yahoo_accepts() -> None:
    start = NOW - dt.timedelta(days=20)
    got = spans(_q(start, NOW), NOW)
    assert [(hi - lo).days for lo, hi in got] == [7, 7, 6]
    assert got[0][0] == start and got[-1][1] == NOW
    assert all(a[1] == b[0] for a, b in itertools.pairwise(got))  # contiguous, no gap, no overlap


def test_an_intraday_end_in_the_future_is_capped_at_now_and_a_future_range_is_left_alone() -> None:
    assert spans(_q(NOW - dt.timedelta(hours=2), NOW + dt.timedelta(days=1), 300), NOW) == [
        (NOW - dt.timedelta(hours=2), NOW)
    ]
    ahead = _q(NOW + dt.timedelta(hours=1), NOW + dt.timedelta(hours=2), 300)
    assert spans(ahead, NOW) == [(ahead.start, ahead.end)]


def _payload(t: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    row = {"t": t, "Open": 1, "High": 2, "Low": 0.5, "Close": 1.5, "Adj Close": 1.4, "Volume": 10}
    return {"symbols": [{"symbol": "AAPL", "vendor_symbol": "AAPL", "meta": meta or {}, "rows": [row]}]}


CLOSE = int(dt.datetime(2026, 11, 11, 21, 0, tzinfo=dt.UTC).timestamp())


@pytest.mark.parametrize(("received", "partial"), [(NOW, True), (NOW.replace(hour=21, minute=1), False)])
def test_today_s_session_bar_is_partial_until_the_regular_close(received: dt.datetime, partial: bool) -> None:
    q = BarsQuery.daily(["AAPL"], dt.date(2026, 11, 11), dt.date(2026, 11, 12))
    payload = _payload("2026-11-11T00:00:00-05:00", {"instrumentType": "EQUITY", "regularEnd": CLOSE})
    (bar,) = bar_rows(payload, Receipt("yfinance", received), query=q, basis=Adjustment.SPLIT)
    assert bar.partial is partial and bar.trade_date == dt.date(2026, 11, 11)


@pytest.mark.parametrize(("received", "partial"), [(NOW, True), (NOW + dt.timedelta(minutes=5), False)])
def test_an_intraday_bar_is_partial_until_its_interval_has_ended(received: dt.datetime, partial: bool) -> None:
    q = _q(NOW - dt.timedelta(hours=1), NOW + dt.timedelta(hours=1), 300)
    (bar,) = bar_rows(
        _payload("2026-11-11T10:00:00-05:00"), Receipt("yfinance", received), query=q, basis=Adjustment.SPLIT
    )
    assert bar.ts_event == NOW and bar.partial is partial


def test_the_range_is_half_open_a_bar_at_end_is_out() -> None:
    q = BarsQuery.daily(["AAPL"], dt.date(2026, 11, 10), dt.date(2026, 11, 11))
    (status,) = bar_rows(_payload("2026-11-11T00:00:00-05:00"), Receipt("y", NOW), query=q, basis=Adjustment.SPLIT)
    assert type(status).__name__ == "InstrumentStatus"
    q_in = BarsQuery.daily(["AAPL"], dt.date(2026, 11, 11), dt.date(2026, 11, 12))
    (bar,) = bar_rows(_payload("2026-11-11T00:00:00-05:00"), Receipt("y", NOW), query=q_in, basis=Adjustment.SPLIT)
    assert bar.trade_date == dt.date(2026, 11, 11)
