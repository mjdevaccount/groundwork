"""TradierHistory's `partial`: a session bar is open until that session's REAL close.

A bound calendar answers the early close (the real XLON calendar: 2025-12-24 closed at 12:30
London); no calendar, or one whose loader raises (no `calendars` extra), keeps the 16:00 New
York bound, which can read a bar partial late but never final early.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from market_ports.adapters.tradier import TradierHistory, tradier_provider
from market_ports.adapters.tradier.bars import NEW_YORK
from market_ports.capabilities import Capability
from market_ports.fetcher import Receipt
from market_ports.queries import BarsQuery
from market_ports.time import SessionCalendar

LONDON = "Europe/London"
EARLY = dt.date(2025, 12, 24)  # XLON closes at 12:30 London
FULL = dt.date(2025, 12, 22)  # XLON closes at 16:30 London


@pytest.fixture(scope="module")
def xlon() -> SessionCalendar:
    return SessionCalendar("XLON", tz=LONDON)


def _no_calendar(code: str) -> Any:
    raise ImportError("no calendars extra")


def _partial(history: TradierHistory, day: dt.date, at: dt.datetime) -> bool:
    body = {"history": {"day": {"date": day.isoformat(), "close": 1}}}
    receipt = Receipt(source="tradier", received_at=at)
    query = BarsQuery.daily(["ABC"], day, day + dt.timedelta(days=1))
    (bar,) = history.transform(query, {"bars": [{"symbol": "ABC", "body": body}]}, receipt)
    return bool(bar.partial)  # type: ignore[attr-defined]


def _london(day: dt.date, hh: int, mm: int) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hh, mm), ZoneInfo(LONDON))


@pytest.mark.parametrize(
    ("day", "hh", "mm", "partial"),
    [
        (EARLY, 12, 29, True),
        (EARLY, 12, 30, False),  # the early bell: the bar is final
        (EARLY, 14, 0, False),
        (FULL, 16, 29, True),
        (FULL, 16, 30, False),
    ],
)
def test_a_bound_calendar_ends_the_bar_at_its_real_bell(
    xlon: SessionCalendar, day: dt.date, hh: int, mm: int, partial: bool
) -> None:
    assert _partial(TradierHistory(calendar=xlon), day, _london(day, hh, mm)) is partial


def test_the_provider_threads_the_calendar_to_daily_bars(xlon: SessionCalendar) -> None:
    history = tradier_provider(calendar=xlon).has[Capability.BARS_DAILY]
    assert isinstance(history, TradierHistory) and history.calendar is xlon
    assert history.close_at(EARLY) == _london(EARLY, 12, 30)


@pytest.mark.parametrize("calendar", [None, SessionCalendar("XLON", tz=LONDON, loader=_no_calendar)])
def test_without_a_calendar_the_close_is_16_00_new_york_never_earlier(calendar: SessionCalendar | None) -> None:
    history = TradierHistory(calendar=calendar)
    assert history.close_at(EARLY) == dt.datetime.combine(EARLY, dt.time(16, 0), NEW_YORK)
    assert _partial(history, EARLY, dt.datetime.combine(EARLY, dt.time(15, 59), NEW_YORK)) is True
    assert _partial(history, EARLY, dt.datetime.combine(EARLY, dt.time(16, 0), NEW_YORK)) is False
