"""Calendar flags over dated events: expiry dates, the flags of a day, coverage, the pre-event window."""

from __future__ import annotations

import datetime as dt

import pytest

from market_ports.time import (
    QUARTERLY_MONTHS,
    CalendarFlags,
    DatedEvent,
    calendar_covered,
    calendar_flags,
    in_pre_event_window,
    quarterly_third_fridays,
    third_friday,
    third_fridays,
)

D = dt.date
WATCH = frozenset({"PRINT_A", "PRINT_B", "MEETING"})
PROOF = frozenset({"PRINT_A"})
H = dt.timedelta(days=40)
#: The calendar's zone in these tests (any fixed offset: only the wall clock is read).
Z = dt.timezone(dt.timedelta(hours=-4))


def _flags(today: dt.date, events: list[DatedEvent]) -> CalendarFlags:
    return calendar_flags(today, events, expiry_kind="EXPIRY", watched=WATCH, proof_kinds=PROOF, horizon=H)


# -- the nominal expiry dates ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "month", "want"),
    [(2026, 1, D(2026, 1, 16)), (2026, 5, D(2026, 5, 15)), (2026, 7, D(2026, 7, 17)), (2027, 10, D(2027, 10, 15))],
)
def test_third_friday(year: int, month: int, want: dt.date) -> None:
    got = third_friday(year, month)
    assert got == want and got.weekday() == 4 and 15 <= got.day <= 21


def test_every_third_friday_is_a_friday_between_the_15th_and_21st_for_years() -> None:
    days = third_fridays(D(2020, 1, 1), D(2031, 1, 1))
    assert len(days) == 132 and all(d.weekday() == 4 and 15 <= d.day <= 21 for d in days)
    walked = [D(2020, 1, 1) + dt.timedelta(days=i) for i in range((D(2031, 1, 1) - D(2020, 1, 1)).days)]
    assert days == [d for d in walked if d.weekday() == 4 and 15 <= d.day <= 21]


def test_the_range_is_half_open_and_crosses_a_year() -> None:
    assert third_fridays(D(2026, 1, 16), D(2026, 3, 20)) == [D(2026, 1, 16), D(2026, 2, 20)]
    assert third_fridays(D(2026, 12, 1), D(2027, 2, 1)) == [D(2026, 12, 18), D(2027, 1, 15)]
    assert third_fridays(D(2026, 1, 17), D(2026, 2, 20)) == []


def test_quarterly_and_a_month_filter() -> None:
    assert quarterly_third_fridays(D(2026, 1, 1), D(2027, 1, 1)) == [
        D(2026, 3, 20),
        D(2026, 6, 19),
        D(2026, 9, 18),
        D(2026, 12, 18),
    ]
    assert {3, 6, 9, 12} == QUARTERLY_MONTHS
    assert third_fridays(D(2026, 1, 1), D(2027, 1, 1), months=[2]) == [D(2026, 2, 20)]
    with pytest.raises(ValueError, match=r"1\.\.12"):
        third_fridays(D(2026, 1, 1), D(2027, 1, 1), months=[13])


# -- coverage: an empty table is not a quiet day, both directions -------------------------------


def test_coverage_needs_a_proof_kind_inside_the_horizon_both_ends_included() -> None:
    today = D(2026, 6, 1)
    assert calendar_covered(today, [DatedEvent(today, "PRINT_A")], proof_kinds=PROOF, horizon=H)
    assert calendar_covered(today, [DatedEvent(today + H, "PRINT_A")], proof_kinds=PROOF, horizon=H)
    beyond = [DatedEvent(today + H + dt.timedelta(days=1), "PRINT_A")]
    assert not calendar_covered(today, beyond, proof_kinds=PROOF, horizon=H)
    past = [DatedEvent(today - dt.timedelta(days=1), "PRINT_A")]
    assert not calendar_covered(today, past, proof_kinds=PROOF, horizon=H)


def test_computed_rows_alone_do_not_prove_coverage() -> None:
    today = D(2026, 6, 1)
    computed = [DatedEvent(D(2026, 6, 19), "EXPIRY"), DatedEvent(D(2026, 6, 2), "MEETING")]
    assert not calendar_covered(today, computed, proof_kinds=PROOF, horizon=H)
    flags = _flags(today, computed)
    assert flags.covered is False and flags.watched_today is None and flags.is_watched_today is None


# -- the flags of one day -----------------------------------------------------------------------


def test_a_covered_quiet_day_is_false_not_none() -> None:
    today = D(2026, 6, 1)
    flags = calendar_flags(
        today,
        [DatedEvent(D(2026, 6, 5), "PRINT_A")],
        expiry_kind="EXPIRY",
        watched=WATCH,
        proof_kinds=PROOF,
        horizon=H,
    )
    assert flags.covered and flags.watched_today == () and flags.is_watched_today is False
    assert (flags.next_watched_kind, flags.days_to_watched) == ("PRINT_A", 4)


def test_the_flags_of_an_event_day() -> None:
    today = D(2026, 6, 19)  # a Friday
    events = [
        DatedEvent(today, "EXPIRY"),
        DatedEvent(today, "QUARTERLY"),
        DatedEvent(today, "PRINT_B"),
        DatedEvent(today, "PRINT_A"),
        DatedEvent(today, "HOLIDAY_LIKE"),
        DatedEvent(D(2026, 5, 15), "EXPIRY"),  # past: ignored
        DatedEvent(D(2026, 7, 17), "EXPIRY"),
    ]
    flags = calendar_flags(today, events, expiry_kind="EXPIRY", watched=WATCH, proof_kinds=PROOF, horizon=H)
    assert flags.kinds_today == {"EXPIRY", "QUARTERLY", "PRINT_A", "PRINT_B", "HOLIDAY_LIKE"}
    assert flags.has("QUARTERLY") and not flags.has("MEETING")
    assert (flags.next_expiry, flags.days_to_expiry, flags.is_expiry_week) == (today, 0, True)
    assert flags.watched_today == ("PRINT_A", "PRINT_B") and flags.is_watched_today is True
    assert (flags.next_watched_kind, flags.days_to_watched) == ("PRINT_A", 0)  # ties by kind name


@pytest.mark.parametrize(
    ("today", "week"),
    [
        (D(2026, 6, 15), True),  # Monday of the expiry week
        (D(2026, 6, 18), True),  # Thursday
        (D(2026, 6, 12), False),  # the Friday before: 7 days out
        (D(2026, 6, 13), False),  # Saturday before: never a weekend
        (D(2026, 6, 14), False),  # Sunday before
    ],
)
def test_the_expiry_week_is_the_monday_to_friday_holding_it(today: dt.date, week: bool) -> None:
    flags = _flags(today, [DatedEvent(D(2026, 6, 19), "EXPIRY")])
    assert flags.is_expiry_week is week


def test_no_expiry_and_no_watched_event_ahead_are_none() -> None:
    flags = calendar_flags(D(2026, 6, 1), [], expiry_kind="EXPIRY", watched=WATCH, proof_kinds=PROOF, horizon=H)
    assert (flags.next_expiry, flags.days_to_expiry, flags.is_expiry_week) == (None, None, False)
    assert (flags.next_watched_kind, flags.days_to_watched, flags.covered) == (None, None, False)
    assert flags.kinds_today == frozenset()


def test_events_may_be_a_one_shot_iterator() -> None:
    today = D(2026, 6, 1)
    flags = calendar_flags(
        today,
        iter([DatedEvent(today, "PRINT_A"), DatedEvent(D(2026, 6, 19), "EXPIRY")]),
        expiry_kind="EXPIRY",
        watched=WATCH,
        proof_kinds=PROOF,
        horizon=H,
    )
    assert flags.covered and flags.watched_today == ("PRINT_A",) and flags.days_to_expiry == 18


# -- the pre-event window -----------------------------------------------------------------------


MEET = [DatedEvent(D(2026, 6, 17), "MEETING"), DatedEvent(D(2026, 7, 29), "MEETING")]
AT = dt.time(14, 0)


@pytest.mark.parametrize(
    ("now", "inside"),
    [
        (dt.datetime(2026, 6, 15, 23, 59, tzinfo=Z), False),  # two days before
        (dt.datetime(2026, 6, 16, 0, 0, tzinfo=Z), True),  # the day before, all day
        (dt.datetime(2026, 6, 16, 23, 59, tzinfo=Z), True),
        (dt.datetime(2026, 6, 17, 13, 59, 59, tzinfo=Z), True),  # the day, before the announcement
        (dt.datetime(2026, 6, 17, 14, 0, tzinfo=Z), False),  # at the announcement
        (dt.datetime(2026, 6, 18, 9, 0, tzinfo=Z), False),  # after: the next one is weeks away
        (dt.datetime(2026, 7, 28, 10, 0, tzinfo=Z), True),
    ],
)
def test_the_window_runs_from_the_day_before_to_the_announcement(now: dt.datetime, inside: bool) -> None:
    assert in_pre_event_window(now, MEET, kind="MEETING", at=AT) is inside


def test_the_window_reads_the_wall_clock_of_an_aware_now_and_widens_with_days_before() -> None:
    aware = dt.datetime(2026, 6, 17, 13, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
    assert in_pre_event_window(aware, MEET, kind="MEETING", at=AT)
    two_before = dt.datetime(2026, 6, 15, 12, 0, tzinfo=Z)
    assert in_pre_event_window(two_before, MEET, kind="MEETING", at=AT, days_before=2)
    assert not in_pre_event_window(two_before, MEET, kind="MEETING", at=AT, days_before=0)
    assert not in_pre_event_window(two_before, MEET, kind="OTHER", at=AT)
    with pytest.raises(ValueError, match="negative"):
        in_pre_event_window(two_before, MEET, kind="MEETING", at=AT, days_before=-1)
