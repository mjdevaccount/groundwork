"""yfinance's interval and period vocabulary: `interval_seconds`, `period_span`, `PERIODS`."""

from __future__ import annotations

import datetime as dt

import pytest

from market_ports.adapters.yahoo import INTERVALS, MAX_START, PERIODS, interval_seconds, period_span

TODAY = dt.date(2026, 3, 10)


@pytest.mark.parametrize(
    ("name", "seconds"),
    [
        ("1m", 60),
        ("2m", 120),
        ("5m", 300),
        ("15m", 900),
        ("30m", 1800),
        ("60m", 3600),
        ("1h", 3600),
        ("90m", 5400),
        ("1d", 86400),
        (" 5M ", 300),
        ("3m", None),
        ("", None),
    ],
)
def test_interval_seconds(name: str, seconds: int | None) -> None:
    assert interval_seconds(name) == seconds


def test_interval_seconds_inverts_intervals() -> None:
    assert all(interval_seconds(name) == s for s, name in INTERVALS.items())


@pytest.mark.parametrize(
    ("period", "days"),
    [
        ("1d", 1),
        ("5d", 5),
        ("1mo", 30),
        ("3mo", 90),
        ("6mo", 180),
        ("1y", 365),
        ("2y", 730),
        ("10y", 3650),
        ("2wk", 14),
        ("45D", 45),
        ("ytd", 69),
    ],
)
def test_period_span(period: str, days: int) -> None:
    assert period_span(period, today=TODAY) == dt.timedelta(days=days)


def test_max_is_unbounded_and_every_documented_period_parses() -> None:
    assert period_span("max", today=TODAY) is None and MAX_START.year == 1900 and MAX_START.tzinfo is dt.UTC
    for p in PERIODS:
        period_span(p, today=TODAY)


@pytest.mark.parametrize("bad", ["", "d", "1q", "x5d", "-1d", "1.5y"])
def test_an_unknown_period_raises(bad: str) -> None:
    with pytest.raises(ValueError, match="unknown yfinance period"):
        period_span(bad, today=TODAY)
