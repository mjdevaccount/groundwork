"""run_arm: fresh output is not enough; the lane's OWN finished run must be inside the limit."""

from __future__ import annotations

import datetime as dt

import pytest

from platform_kit.lanes.freshness import WALL, run_arm

NOW = dt.datetime(2026, 8, 18, 15, 0, tzinfo=dt.UTC)


class _Blind:
    """A clock that cannot count any span."""

    name = "blind"

    def hours(self, start: dt.datetime, end: dt.datetime) -> float | None:
        return None


def test_must_fire_fresh_output_from_another_writer_with_no_recent_run_is_stopped() -> None:
    last_run = NOW - dt.timedelta(hours=30)
    assert run_arm("ok", last_run=last_run, limit_h=24.0, clock=WALL, now=NOW) == "STOPPED"


def test_a_run_inside_the_limit_keeps_ok() -> None:
    last_run = NOW - dt.timedelta(hours=2)
    assert run_arm("ok", last_run=last_run, limit_h=24.0, clock="wall", now=NOW) == "ok"


def test_no_run_at_all_is_stopped() -> None:
    assert run_arm("ok", last_run=None, limit_h=24.0, clock=WALL, now=NOW) == "STOPPED"


@pytest.mark.parametrize("state", ["STALE", "STOPPED", "unknown", "paused", "HELD_LONG"])
def test_any_other_state_passes_through(state: str) -> None:
    assert run_arm(state, last_run=None, limit_h=None, clock=WALL, now=NOW) == state


def test_no_limit_or_an_uncountable_silence_is_unknown_never_ok() -> None:
    last_run = NOW - dt.timedelta(hours=1)
    assert run_arm("ok", last_run=last_run, limit_h=None, clock=WALL, now=NOW) == "unknown"
    assert run_arm("ok", last_run=last_run, limit_h=24.0, clock=_Blind(), now=NOW) == "unknown"
