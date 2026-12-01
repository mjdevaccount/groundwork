"""Calendar flags over dated events: what today is, the next event, and whether the table knows.

Standard library only (no extra, no clock read: `today` and `now` are always passed in).

A consumer keeps a table of dated events (an expiry day, a holiday, a scheduled economic print),
each a `DatedEvent(day, kind)`, and asks three questions of it:

- `calendar_flags(today, events, ...)`: the kinds on `today`, the next expiry and whether this is
  its week, and the next WATCHED event (the kinds the consumer cares about, e.g. high-impact
  prints) with how many days away it is.
- `calendar_covered(today, events, ...)`: does the table KNOW about the events ahead? An empty
  table and a quiet day are different facts. Some kinds are computed (expiries, holidays) and
  stay present when the feed that writes the scheduled prints has died, so presence of ANY row
  proves nothing; coverage is proved only by a PROOF kind (one the live feed alone writes, with a
  known maximum gap) inside the horizon. When it is not proved, the watched-event flags are
  None, never False: "no print today" would be the missing rows talking.
- `in_pre_event_window(now, events, ...)`: from `days_before` days before an event of one kind
  through its announcement time on the day itself.

Every kind name is the consumer's vocabulary and is passed in; this module names none.

`third_fridays` / `quarterly_third_fridays` are the nominal monthly and quarterly expiry dates (the
third Friday of a month). They are NOMINAL: an exchange holiday on that Friday moves the real
expiry, and shifting it is the consumer's call (`SessionCalendar.prev_session`, for one).

Library checked: exchange_calendars and pandas_market_calendars answer session questions, not
"is a scheduled print inside the next N days, and does the table know"; dateutil's `rrule` can
spell a third Friday but adds a dependency for one line of arithmetic.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import NamedTuple

__all__ = [
    "QUARTERLY_MONTHS",
    "CalendarFlags",
    "DatedEvent",
    "calendar_covered",
    "calendar_flags",
    "in_pre_event_window",
    "quarterly_third_fridays",
    "third_friday",
    "third_fridays",
]

_FRIDAY = 4
#: The quarterly expiry cycle: March, June, September, December.
QUARTERLY_MONTHS: frozenset[int] = frozenset({3, 6, 9, 12})


class DatedEvent(NamedTuple):
    """One event on one calendar day.

    Attributes:
        day: the event's date, in the calendar's own zone.
        kind: the consumer's label for it.
    """

    day: dt.date
    kind: str


def third_friday(year: int, month: int) -> dt.date:
    """The third Friday of `month` in `year` (always the 15th to the 21st)."""
    first = dt.date(year, month, 1)
    return first + dt.timedelta(days=(_FRIDAY - first.weekday()) % 7 + 14)


def third_fridays(start: dt.date, end: dt.date, *, months: Collection[int] | None = None) -> list[dt.date]:
    """Every third Friday with `start <= day < end`, ascending; only in `months` when given.

    Raises:
        ValueError: a month outside 1 to 12.
    """
    if months is not None and not set(months) <= set(range(1, 13)):
        raise ValueError(f"months must be in 1..12, got {sorted(months)}")
    out: list[dt.date] = []
    year, month = start.year, start.month
    while dt.date(year, month, 1) < end:
        day = third_friday(year, month)
        if start <= day < end and (months is None or month in months):
            out.append(day)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def quarterly_third_fridays(start: dt.date, end: dt.date) -> list[dt.date]:
    """The third Fridays of March, June, September and December with `start <= day < end`."""
    return third_fridays(start, end, months=QUARTERLY_MONTHS)


def calendar_covered(
    today: dt.date, events: Iterable[DatedEvent], *, proof_kinds: Collection[str], horizon: dt.timedelta
) -> bool:
    """Whether an event of a `proof_kinds` kind falls on `[today, today + horizon]` (both ends in).

    Args:
        today: the day asked about.
        events: the calendar's rows, any order.
        proof_kinds: kinds only the live scheduled-events feed writes. Pick the horizon longer than
            their largest gap (a monthly print: more than 35 days), or a healthy table reads as
            uncovered between two prints.
        horizon: how far ahead the proof may sit. A caller that loaded a narrower window than
            this cannot prove coverage and gets False.
    """
    last = today + horizon
    return any(today <= e.day <= last for e in events if e.kind in proof_kinds)


@dataclass(frozen=True, slots=True)
class CalendarFlags:
    """What the calendar says about one day.

    Attributes:
        today: the day.
        kinds_today: every kind with an event on `today`.
        next_expiry: the first `expiry_kind` event on or after `today`; None when there is none.
        days_to_expiry: days from `today` to `next_expiry`; None with it.
        is_expiry_week: `next_expiry` falls in the Monday-to-Friday week of `today` (never on a
            weekend `today`).
        covered: `calendar_covered` for this day.
        watched_today: the watched kinds on `today`, sorted; None when not `covered`.
        next_watched_kind: the kind of the first watched event on or after `today` (ties by
            kind name); None when there is none.
        days_to_watched: days to that event; None with it.
    """

    today: dt.date
    kinds_today: frozenset[str]
    next_expiry: dt.date | None
    days_to_expiry: int | None
    is_expiry_week: bool
    covered: bool
    watched_today: tuple[str, ...] | None
    next_watched_kind: str | None
    days_to_watched: int | None

    @property
    def is_watched_today(self) -> bool | None:
        """Whether a watched event is on `today`; None when the calendar is not `covered`."""
        return None if self.watched_today is None else bool(self.watched_today)

    def has(self, kind: str) -> bool:
        """Whether an event of `kind` is on `today`."""
        return kind in self.kinds_today


def calendar_flags(
    today: dt.date,
    events: Iterable[DatedEvent],
    *,
    expiry_kind: str,
    watched: Collection[str],
    proof_kinds: Collection[str],
    horizon: dt.timedelta,
) -> CalendarFlags:
    """The flags of `today` from the calendar's rows.

    Args:
        today: the day asked about.
        events: the calendar's rows, any order; past rows are ignored where only the future counts.
        expiry_kind: the kind that marks an expiry day.
        watched: the kinds `watched_today` and `next_watched_kind` read.
        proof_kinds: as `calendar_covered`.
        horizon: as `calendar_covered`.
    """
    rows = list(events)
    expiries = sorted(e.day for e in rows if e.kind == expiry_kind and e.day >= today)
    next_expiry = expiries[0] if expiries else None
    days_to_expiry = (next_expiry - today).days if next_expiry is not None else None
    ahead = sorted((e.day, e.kind) for e in rows if e.kind in watched and e.day >= today)
    covered = calendar_covered(today, rows, proof_kinds=proof_kinds, horizon=horizon)
    kinds_today = frozenset(e.kind for e in rows if e.day == today)
    return CalendarFlags(
        today=today,
        kinds_today=kinds_today,
        next_expiry=next_expiry,
        days_to_expiry=days_to_expiry,
        is_expiry_week=days_to_expiry is not None and 0 <= days_to_expiry <= _FRIDAY - today.weekday(),
        covered=covered,
        watched_today=tuple(sorted(kinds_today & frozenset(watched))) if covered else None,
        next_watched_kind=ahead[0][1] if ahead else None,
        days_to_watched=(ahead[0][0] - today).days if ahead else None,
    )


def in_pre_event_window(
    now: dt.datetime, events: Iterable[DatedEvent], *, kind: str, at: dt.time, days_before: int = 1
) -> bool:
    """Whether `now` is in the run-up to the next `kind` event.

    Inside means any time on the `days_before` days before it, or on its day before `at` (its
    announcement time).

    `now` is read in its own zone (its date and wall-clock time), so pass it in the calendar's
    zone. Only the NEXT event on or after `now`'s date counts.

    Raises:
        ValueError: a negative `days_before`.
    """
    if days_before < 0:
        raise ValueError("days_before must not be negative")
    today = now.date()
    upcoming = sorted(e.day for e in events if e.kind == kind and e.day >= today)
    if not upcoming:
        return False
    days_to = (upcoming[0] - today).days
    if days_to == 0:
        return now.time() < at
    return days_to <= days_before
