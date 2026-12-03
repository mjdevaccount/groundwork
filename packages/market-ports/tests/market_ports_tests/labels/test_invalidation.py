"""labels.invalidation: the kill rule (a close beyond a level by a margin before a deadline)."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import pytest

from market_ports.errors import MarketPortsError
from market_ports.labels import Invalidation, InvalidationError

UTC = dt.UTC
CLOSE = dt.datetime(2026, 12, 3, 21, 0, tzinfo=UTC)


def _clause(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"level": 100.0, "margin": 0.5, "kill_side": "below", "deadline": CLOSE.isoformat()}
    base.update(over)
    return base


def test_below_kills_only_strictly_past_level_minus_margin() -> None:
    inv = Invalidation(100.0, 0.5, "below", CLOSE)
    assert inv.kill_price == 99.5
    assert inv.crossed(99.49)
    assert not inv.crossed(99.5)  # touching the kill price is not a kill
    assert not inv.crossed(150.0)


def test_above_kills_only_strictly_past_level_plus_margin() -> None:
    inv = Invalidation(100.0, 0.5, "above", CLOSE)
    assert inv.kill_price == 100.5
    assert inv.crossed(100.51)
    assert not inv.crossed(100.5)
    assert not inv.crossed(50.0)


def test_zero_margin_kills_on_any_close_beyond_the_level() -> None:
    inv = Invalidation(100.0, 0.0, "above", CLOSE)
    assert inv.kill_price == 100.0
    assert inv.crossed(100.0001)
    assert not inv.crossed(100.0)


def test_breached_is_crossed_before_the_deadline_never_at_or_after() -> None:
    inv = Invalidation(100.0, 0.0, "below", CLOSE)
    before = CLOSE - dt.timedelta(minutes=1)
    assert inv.breached(99.0, before)
    assert not inv.breached(99.0, CLOSE)  # at the deadline the read EXPIRED, it did not fail
    assert not inv.breached(99.0, CLOSE + dt.timedelta(minutes=1))
    assert not inv.breached(101.0, before)
    assert inv.expired(CLOSE)
    assert not inv.expired(before)


def test_no_deadline_runs_the_price_leg_alone() -> None:
    inv = Invalidation(100.0, 0.0, "below")
    assert not inv.expired(CLOSE)
    assert inv.breached(99.0, CLOSE + dt.timedelta(days=365))


@pytest.mark.parametrize(
    ("inv", "reason"),
    [
        (Invalidation(None, 0.0, "below", CLOSE), "lacks a concrete level"),  # type: ignore[arg-type]
        (Invalidation(True, 0.0, "below", CLOSE), "lacks a concrete level"),
        (Invalidation(math.nan, 0.0, "below", CLOSE), "lacks a concrete level"),
        (Invalidation(100.0, -0.01, "below", CLOSE), "lacks a concrete margin"),
        (Invalidation(100.0, math.inf, "below", CLOSE), "lacks a concrete margin"),
        (Invalidation(100.0, "0.5", "below", CLOSE), "lacks a concrete margin"),  # type: ignore[arg-type]
        (Invalidation(100.0, 0.0, "sideways", CLOSE), "lacks kill_side"),  # type: ignore[arg-type]
        (Invalidation(100.0, 0.0, "below"), "lacks the clock"),
        (Invalidation(100.0, 0.0, "below", dt.datetime(2026, 12, 3, 16, 0)), "has a naive clock"),  # noqa: DTZ001
    ],
)
def test_validate_names_the_first_missing_piece(inv: Invalidation, reason: str) -> None:
    with pytest.raises(InvalidationError) as err:
        inv.validate()
    assert err.value.reason == reason
    assert str(err.value) == f"invalidation {reason}"


def test_the_checks_run_in_grammar_order() -> None:
    with pytest.raises(InvalidationError) as err:
        Invalidation(None, -1.0, "nope", None).validate()  # type: ignore[arg-type]
    assert err.value.reason == "lacks a concrete level"


def test_error_is_a_market_ports_error_and_a_value_error() -> None:
    assert issubclass(InvalidationError, MarketPortsError)
    assert issubclass(InvalidationError, ValueError)


def test_a_concrete_clause_validates_and_an_int_level_is_a_number() -> None:
    Invalidation(100, 0, "above", CLOSE).validate()


def test_from_mapping_reads_an_iso_deadline_and_floats_the_numbers() -> None:
    inv = Invalidation.from_mapping(_clause(level=685, margin=0))
    assert inv == Invalidation(685.0, 0.0, "below", CLOSE)
    assert isinstance(inv.level, float)
    assert isinstance(inv.margin, float)


def test_from_mapping_takes_a_datetime_and_a_named_deadline_key() -> None:
    inv = Invalidation.from_mapping(
        {"level": 1.0, "margin": 0.0, "kill_side": "above", "kill_by": CLOSE}, deadline_key="kill_by"
    )
    assert inv.deadline == CLOSE


def test_from_mapping_without_a_deadline_key_reads_the_price_leg_only() -> None:
    inv = Invalidation.from_mapping({"level": 1.0, "margin": 0.0, "kill_side": "above"}, deadline_key=None)
    assert inv.deadline is None
    assert inv.crossed(1.5)
    # a junk deadline is never read when the caller runs its own clock
    assert Invalidation.from_mapping(_clause(deadline="not a time"), deadline_key=None).deadline is None


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        ({}, "lacks a concrete level"),
        (_clause(level="100"), "lacks a concrete level"),
        (_clause(margin=None), "lacks a concrete margin"),
        (_clause(kill_side=None), "lacks kill_side"),
        (_clause(deadline=None), "lacks the clock"),
        (_clause(deadline="16:00 ET"), "has an unreadable clock"),
        (_clause(deadline=1764795600), "has an unreadable clock"),
        (_clause(deadline="2026-12-03T16:00:00"), "has a naive clock"),
    ],
)
def test_from_mapping_refuses_a_clause_that_is_not_concrete(clause: dict[str, Any], reason: str) -> None:
    with pytest.raises(InvalidationError) as err:
        Invalidation.from_mapping(clause)
    assert err.value.reason == reason


def test_a_clause_is_frozen() -> None:
    inv = Invalidation(100.0, 0.0, "below", CLOSE)
    with pytest.raises(AttributeError):
        inv.level = 1.0  # type: ignore[misc]


def test_an_unknown_side_never_kills() -> None:
    inv = Invalidation(100.0, 0.0, "sideways", CLOSE)  # type: ignore[arg-type]
    assert not inv.crossed(-1e9)
    assert not inv.crossed(1e9)


def test_an_int_too_large_for_a_float_is_refused_not_overflowed() -> None:
    with pytest.raises(InvalidationError) as err:
        Invalidation(10**400, 0.0, "below", CLOSE).validate()
    assert err.value.reason == "lacks a concrete level"
    with pytest.raises(InvalidationError):
        Invalidation.from_mapping(_clause(margin=10**400))


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        (_clause(level=True), "lacks a concrete level"),
        (_clause(level=math.nan), "lacks a concrete level"),
        (_clause(margin=-math.inf), "lacks a concrete margin"),
        (_clause(deadline=""), "has an unreadable clock"),
    ],
)
def test_from_mapping_refuses_what_validate_refuses(clause: dict[str, Any], reason: str) -> None:
    with pytest.raises(InvalidationError) as err:
        Invalidation.from_mapping(clause)
    assert err.value.reason == reason
