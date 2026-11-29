"""SessionCalendar: the real XLON calendar for the answers, a scripted loader for the failure policies.

Fixed dates: 2026-12-25 (Friday) and 2026-12-28 (Monday) are closed, 2026-12-24 closes early at
12:30 London, and 1990-01-02 is far outside exchange_calendars' default window (about 20 years
back), so it is out of bounds on any day these tests run.
"""

from __future__ import annotations

import datetime as dt
import sys
from typing import Any

import pytest

from market_ports.time import CalendarUnavailable, Session, SessionCalendar, load_exchange_calendar

CODE = "XLON"
TZ = "Europe/London"
HOLIDAY = dt.date(2026, 12, 25)
HALF_DAY = dt.date(2026, 12, 24)
OLD = dt.date(1990, 1, 2)
UTC = dt.UTC


def _d(day: int) -> dt.date:
    return dt.date(2026, 12, day)


def _broken(code: str) -> Any:
    raise RuntimeError(f"no {code} today")


@pytest.fixture(scope="module")
def xlon() -> SessionCalendar:
    return SessionCalendar(CODE, tz=TZ)


def test_the_loader_names_the_extra_when_it_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "exchange_calendars", None)
    with pytest.raises(ImportError, match=r"market-ports\[calendars\]"):
        load_exchange_calendar(CODE)


def test_a_guard_degrades_and_a_reporter_refuses_when_the_calendar_cannot_load() -> None:
    cal = SessionCalendar(CODE, tz=TZ, loader=_broken)
    assert cal.calendar() is None
    assert cal.in_bounds(HOLIDAY) is False
    assert cal.is_session(HOLIDAY) is True  # the weekday walk: a holiday counts
    assert cal.is_session(_d(26)) is False
    assert cal.next_session(HOLIDAY) == _d(28)
    assert cal.prev_session(_d(28)) == HOLIDAY
    assert cal.bells(HOLIDAY) is None  # a bell it would have to invent is unknown
    with pytest.raises(CalendarUnavailable, match=CODE):
        cal.sessions_in_range(HALF_DAY, HOLIDAY)
    with pytest.raises(CalendarUnavailable):
        cal.schedule(HALF_DAY, HOLIDAY)
    start = dt.datetime(2026, 12, 25, tzinfo=UTC)
    assert cal.session_hours(start, start + dt.timedelta(hours=5)) == 5.0  # holidays count, never blind


def test_a_failed_load_is_cached_for_guards_and_retried_by_a_strict_caller() -> None:
    calls: list[str] = []
    real = load_exchange_calendar(CODE)

    def flaky(code: str) -> Any:
        calls.append(code)
        if len(calls) == 1:
            raise RuntimeError("first load fails")
        return real

    cal = SessionCalendar(CODE, tz=TZ, loader=flaky)
    assert cal.calendar() is None
    assert cal.calendar() is None
    assert calls == [CODE]  # a guard does not retry
    assert cal.calendar(strict=True) is real
    assert cal.calendar() is real
    assert calls == [CODE, CODE]


def test_session_days_skip_holidays(xlon: SessionCalendar) -> None:
    assert xlon.tz.key == TZ
    assert xlon.is_session(HOLIDAY) is False
    assert xlon.is_session(HALF_DAY) is True
    assert xlon.next_session(HALF_DAY) == _d(29)
    assert xlon.prev_session(_d(29)) == HALF_DAY
    assert xlon.sessions_in_range(_d(23), _d(29)) == [_d(23), HALF_DAY, _d(29)]


def test_outside_the_window_a_guard_walks_weekdays_and_a_range_clips(xlon: SessionCalendar) -> None:
    assert xlon.in_bounds(OLD) is False
    assert xlon.is_session(OLD) is True
    assert xlon.next_session(dt.date(1990, 1, 5)) == dt.date(1990, 1, 8)
    assert xlon.prev_session(dt.date(1990, 1, 8)) == dt.date(1990, 1, 5)
    assert xlon.sessions_in_range(OLD, OLD + dt.timedelta(days=30)) == []
    assert xlon.bells(OLD) is None


def test_bells_and_the_schedule_carry_the_real_half_day_close(xlon: SessionCalendar) -> None:
    half = Session(HALF_DAY, dt.datetime(2026, 12, 24, 8, tzinfo=UTC), dt.datetime(2026, 12, 24, 12, 30, tzinfo=UTC))
    assert xlon.bells(HALF_DAY) == half
    assert xlon.bells(HOLIDAY) is None
    sched = xlon.schedule(_d(23), _d(29))
    assert [s.day for s in sched] == [_d(23), HALF_DAY, _d(29)]
    assert sched[1] == half
    assert sched[0].close == dt.datetime(2026, 12, 23, 16, 30, tzinfo=UTC)


def test_a_schedule_reaches_past_the_default_window_without_replacing_the_shared_calendar(
    xlon: SessionCalendar,
) -> None:
    shared = xlon.calendar()
    far = shared.last_session.date() + dt.timedelta(days=400)
    sched = xlon.schedule(far, far + dt.timedelta(days=10))
    assert sched
    assert all(s.open.tzinfo is UTC for s in sched)
    assert load_exchange_calendar(CODE) is shared


def test_ages_and_recency_count_sessions(xlon: SessionCalendar) -> None:
    assert xlon.sessions_between(_d(23), _d(29)) == 2
    assert xlon.sessions_between(_d(29), _d(23)) == 0
    assert xlon.recent_sessions(3, _d(27)) == [HALF_DAY, _d(23), _d(22)]
    assert xlon.is_recent_session(_d(23), _d(27)) is True
    assert xlon.is_recent_session(_d(22), _d(27)) is False


class _NeverOpen:
    """A calendar on which nothing trades: the bounded scan must stop."""

    first_session = dt.datetime(2000, 1, 1, tzinfo=UTC)
    last_session = dt.datetime(2100, 1, 1, tzinfo=UTC)

    def is_session(self, _day: str) -> bool:
        return False


def test_the_recent_scan_is_bounded() -> None:
    cal = SessionCalendar(CODE, tz=TZ, loader=lambda _c: _NeverOpen())
    assert cal.recent_sessions(2, _d(30)) == []
    assert cal.is_recent_session(_d(30), _d(30)) is False


def test_day_bounds_are_local_midnights(xlon: SessionCalendar) -> None:
    lo, hi = xlon.day_bounds(dt.date(2026, 10, 25))  # the fall-back day is 25 hours
    assert lo.isoformat() == "2026-10-25T00:00:00+01:00"
    assert (hi.astimezone(UTC) - lo.astimezone(UTC)) == dt.timedelta(hours=25)


def test_session_hours_cut_weekends_and_holidays(xlon: SessionCalendar) -> None:
    fri_close = dt.datetime(2026, 12, 18, 16, 30, tzinfo=xlon.tz)
    mon_open = dt.datetime(2026, 12, 21, 8, tzinfo=xlon.tz)
    assert xlon.session_hours(fri_close, mon_open) == 15.5
    wed = dt.datetime(2026, 12, 23, 12, tzinfo=xlon.tz)
    assert xlon.session_hours(wed, wed + dt.timedelta(days=2)) == 36.0  # the 25th is cut
    assert xlon.session_hours(mon_open, fri_close) == 0.0
    assert xlon.session_hours(dt.datetime(1990, 1, 2, tzinfo=UTC), mon_open) is None
    with pytest.raises(ValueError, match="aware"):
        xlon.session_hours(dt.datetime(2026, 12, 18), mon_open)  # noqa: DTZ001
