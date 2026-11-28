"""A business-hours clock for the tests, built the way a consumer would build one: weekdays open
09:30-16:00 local time, minus a holiday list, with one early close, counting only the hours inside
them. The library itself holds no calendar -- this lives in the tests, registered under a test-only
name."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from platform_kit.lanes import freshness as f

TZ = ZoneInfo("America/New_York")
FIRST, LAST = dt.date(2026, 1, 1), dt.date(2027, 12, 31)  # outside this window the clock cannot answer
HOLIDAYS = frozenset({dt.date(2026, 11, 26), dt.date(2026, 12, 25), dt.date(2027, 1, 1), dt.date(2027, 1, 18)})
EARLY_CLOSE = {dt.date(2026, 11, 27): dt.time(13, 0)}
OPEN, CLOSE = dt.time(9, 30), dt.time(16, 0)


def is_open_day(day: dt.date) -> bool:
    return day.weekday() < 5 and day not in HOLIDAYS


class TestHoursClock:
    """Hours of [start, end] inside the open hours. None outside the clock's window."""

    __test__ = False  # not a pytest class
    name = "t_hours"

    def __init__(self) -> None:
        self.answer: bool = True  # flip to False to make the clock "unreadable"

    def hours(self, start: dt.datetime, end: dt.datetime) -> float | None:
        if not self.answer:
            return None
        if end <= start:
            return 0.0
        first, last = start.astimezone(TZ).date(), end.astimezone(TZ).date()
        if first < FIRST or last > LAST:
            return None
        total, day = 0.0, first
        while day <= last:
            if is_open_day(day):
                lo = max(start, dt.datetime.combine(day, OPEN, tzinfo=TZ))
                hi = min(end, dt.datetime.combine(day, EARLY_CLOSE.get(day, CLOSE), tzinfo=TZ))
                total += max(0.0, (hi - lo).total_seconds() / 3600.0)
            day += dt.timedelta(days=1)
        return total


_CLOCK: TestHoursClock | None = None


def hours_clock() -> TestHoursClock:
    """The one registered instance (registering a second object under the name would be refused)."""
    global _CLOCK  # noqa: PLW0603 - one registered instance per process, by design
    if _CLOCK is None:
        _CLOCK = TestHoursClock()
        f.register_clock(_CLOCK)
    _CLOCK.answer = True
    return _CLOCK


def at(y: int, mo: int, d: int, h: int, mi: int = 0) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, tzinfo=TZ)
