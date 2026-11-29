"""Session-day math over one exchange calendar: which days trade, and when their bells ring.

`SessionCalendar("XLON", tz="Europe/London")` binds one exchange_calendars calendar (the
`calendars` extra) and answers the questions a market-data consumer keeps re-deriving by hand:
is this day a session, the one before or after it, the sessions in a range, their real open and
close (a half day's early close included), the sessions between two dates, and how many hours of
a span fall on session days.

TWO FAILURE POLICIES, ONE OBJECT. `calendar()` returns None when the calendar cannot load (the
extra is missing, or the vendor raised), so a GUARD (is the market open, may a job run) degrades
to a Monday-Friday walk and still reaches a verdict. `calendar(strict=True)` raises
`CalendarUnavailable` instead: a REPORTER (a session table, a study over a date range) has no
honest answer without the calendar, and a list of weekdays labelled as sessions is the bug it
exists to stop. A failed load is cached for guards, but a strict caller retries it, so one failed
load does not leave every reporter refusing for the life of the process.

THE WINDOW. exchange_calendars builds a calendar over a default window (about 20 years back to
1 year ahead) that rolls forward daily, and raises `DateOutOfBounds` outside it. Every lookup here
checks `in_bounds` first: a guard method degrades to the weekday walk there, `session_hours`
answers None (unknown), and the range methods clip to the window. A wider schedule
(`schedule(start, end)`) builds a calendar of the bound one's class over exactly that window,
never a ranged `get_calendar(code, start=...)`, which would replace the shared cached object
every other caller holds.

Library checked: exchange_calendars (the maintained successor of trading_calendars; 50+
exchanges, half days, the session/minute API). This module adds the failure policies and the
window checks, not calendar data.
"""

from __future__ import annotations

import datetime as dt
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib import import_module
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from market_ports.errors import MarketPortsError

__all__ = ["CalendarUnavailable", "Session", "SessionCalendar", "load_exchange_calendar"]

_WEEKEND = 5
#: exchange_calendars' constructor reads `Series.values` on tz-aware data, which pandas 3.1
#: deprecates (`Pandas4Warning`). The vendor's code, not ours and not the consumer's to act on, so
#: it is silenced around construction only: a consumer running with warnings as errors can still
#: build a calendar, and every other warning still reaches it.
_VENDOR_DEPRECATION = "Series.values returning an ndarray that drops timezone"


@contextmanager
def _quiet_construction() -> Iterator[None]:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=_VENDOR_DEPRECATION)
        yield


class CalendarUnavailable(MarketPortsError):
    """A strict caller asked for the calendar and it could not load."""


class Session(NamedTuple):
    """One trading session: its date and its real bells, aware UTC."""

    day: dt.date
    open: dt.datetime
    close: dt.datetime


def load_exchange_calendar(code: str) -> Any:
    """The shared, cached exchange_calendars calendar for `code` (its default window).

    Raises:
        ImportError: the `calendars` extra is not installed; the message names it.
    """
    try:
        exchange_calendars = import_module("exchange_calendars")
    except ImportError as exc:
        raise ImportError(
            "session calendars need the `calendars` extra: pip install 'market-ports[calendars]'"
        ) from exc
    with _quiet_construction():
        return exchange_calendars.get_calendar(code)


def _utc(ts: Any) -> dt.datetime:
    value: dt.datetime = ts.to_pydatetime()
    return value.astimezone(dt.UTC)


class SessionCalendar:
    """Session-day math over one exchange calendar, with a guard and a reporter failure policy.

    Args:
        code: the exchange_calendars code (an ISO 10383 MIC such as ``XLON``).
        tz: the exchange's local zone; a session DAY is a date on this clock. Used by
            `day_bounds` and `session_hours`, which must work on the degrade path too.
        loader: builds the calendar from `code` (the test seam); `load_exchange_calendar` by
            default.
    """

    def __init__(self, code: str, *, tz: str | ZoneInfo, loader: Callable[[str], Any] = load_exchange_calendar) -> None:
        self.code: str = code
        self.tz: ZoneInfo = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self._loader = loader
        self._cal: Any = None
        self._failed: BaseException | None = None

    def calendar(self, *, strict: bool = False) -> Any:
        """The bound exchange_calendars calendar, loaded once.

        Default (a guard): None when it cannot load. `strict=True` (a reporter): raise instead,
        retrying a load that failed earlier.

        Raises:
            CalendarUnavailable: `strict` and the calendar cannot load.
        """
        if self._cal is None and (self._failed is None or strict):
            try:
                self._cal = self._loader(self.code)
                self._failed = None
            except Exception as exc:  # cached for guards, re-raised to strict callers below
                self._failed = exc
        if self._cal is None:
            if strict:
                raise CalendarUnavailable(f"the {self.code} calendar is unavailable") from self._failed
            return None
        return self._cal

    def in_bounds(self, day: dt.date) -> bool:
        """Is `day` inside the loaded calendar's window? False without a calendar."""
        cal = self.calendar()
        return cal is not None and bool(cal.first_session.date() <= day <= cal.last_session.date())

    def is_session(self, day: dt.date) -> bool:
        """Is `day` a trading session? Monday-Friday is the degrade path, never the rule."""
        if self.in_bounds(day):
            return bool(self.calendar().is_session(day.isoformat()))
        return day.weekday() < _WEEKEND

    def next_session(self, day: dt.date) -> dt.date:
        """The first session strictly after `day`; weekday stepping on the degrade path."""
        nxt = day + dt.timedelta(days=1)
        if self.in_bounds(nxt):
            found: dt.date = self.calendar().date_to_session(nxt.isoformat(), direction="next").date()
            return found
        while nxt.weekday() >= _WEEKEND:
            nxt += dt.timedelta(days=1)
        return nxt

    def prev_session(self, day: dt.date) -> dt.date:
        """The last session strictly before `day`; weekday stepping on the degrade path."""
        prv = day - dt.timedelta(days=1)
        if self.in_bounds(prv):
            found: dt.date = self.calendar().date_to_session(prv.isoformat(), direction="previous").date()
            return found
        while prv.weekday() >= _WEEKEND:
            prv -= dt.timedelta(days=1)
        return prv

    def sessions_in_range(self, lo: dt.date, hi: dt.date) -> list[dt.date]:
        """Every session in `[lo, hi]`, oldest first, clipped to the calendar's window.

        Raises:
            CalendarUnavailable: the calendar cannot load (never a list of weekdays).
        """
        cal = self.calendar(strict=True)
        lo, hi = max(lo, cal.first_session.date()), min(hi, cal.last_session.date())
        if lo > hi:
            return []
        return [ts.date() for ts in cal.sessions_in_range(lo.isoformat(), hi.isoformat())]

    def schedule(self, start: dt.date, end: dt.date) -> list[Session]:
        """Every session in `[start, end]` with its real bells, over exactly that window.

        Builds a calendar of the bound one's class spanning the window, so a range past the
        default window's edge is answered and the shared cached calendar is never replaced.

        Raises:
            CalendarUnavailable: the calendar cannot load.
        """
        with _quiet_construction():
            cal = type(self.calendar(strict=True))(start=start.isoformat(), end=end.isoformat())
        sched = cal.schedule.loc[start.isoformat() : end.isoformat()]
        return [
            Session(ts.date(), _utc(o), _utc(c))
            for ts, o, c in zip(sched.index, sched["open"], sched["close"], strict=True)
        ]

    def bells(self, day: dt.date) -> Session | None:
        """`day`'s real open and close, aware UTC.

        None for a non-session or out-of-window day, or without a calendar: a bell this module
        would have to invent is unknown.
        """
        if not self.in_bounds(day) or not self.is_session(day):
            return None
        cal = self.calendar()
        key = day.isoformat()
        return Session(day, _utc(cal.session_open(key)), _utc(cal.session_close(key)))

    def sessions_between(self, a: dt.date, b: dt.date) -> int:
        """Sessions in `(a, b]`: an artefact's age in trading days. Degrades with `is_session`."""
        n, d = 0, a
        while d < b:
            d += dt.timedelta(days=1)
            n += self.is_session(d)
        return n

    def recent_sessions(self, n: int, end: dt.date) -> list[dt.date]:
        """The `n` most recent sessions at or before `end`, newest first.

        A bounded scan (3n + 14 days covers any run of holidays), so a calendar-less environment
        cannot loop; it may then return fewer than `n`.
        """
        out: list[dt.date] = []
        d = end
        for _ in range(n * 3 + 14):
            if len(out) >= n:
                break
            if self.is_session(d):
                out.append(d)
            d -= dt.timedelta(days=1)
        return out

    def is_recent_session(self, day: dt.date, asof: dt.date, n: int = 2) -> bool:
        """Is `day` on or after the `n`-th most recent session at or before `asof`?

        With n=2 a Tuesday accepts Monday, a Monday accepts Friday, and the Tuesday after a
        Monday holiday accepts Friday.
        """
        sessions = self.recent_sessions(n, asof)
        return len(sessions) == n and day >= sessions[-1]

    def day_bounds(self, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
        """`[start, end)` of `day` on the exchange's clock, aware: local midnight to midnight.

        A daylight-saving change day is 23 or 25 hours; convert to UTC before subtracting.
        """
        start = dt.datetime.combine(day, dt.time.min, tzinfo=self.tz)
        end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=self.tz)
        return start, end

    def session_hours(self, start: dt.datetime, end: dt.datetime) -> float | None:
        """Hours of `[start, end)` that fall on session days, weekends and holidays cut out.

        Whole local days: a silence clock for something that only runs on session days. Both ends must be aware. Degrades with `is_session` (holidays then count, stricter, never
        blind). A span reaching outside a loaded calendar's window is None (unknown), never a
        clamp to the window's edge and never 0.

        Raises:
            ValueError: an end is naive.
        """
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("session_hours needs aware datetimes")
        if end <= start:
            return 0.0
        day, last = start.astimezone(self.tz).date(), end.astimezone(self.tz).date()
        if self.calendar() is not None and not (self.in_bounds(day) and self.in_bounds(last)):
            return None
        total = 0.0
        while day <= last:
            if self.is_session(day):
                day_lo, day_hi = self.day_bounds(day)
                lo, hi = max(start, day_lo), min(end, day_hi)
                total += max(0.0, (hi.astimezone(dt.UTC) - lo.astimezone(dt.UTC)).total_seconds() / 3600.0)
            day += dt.timedelta(days=1)
        return total
