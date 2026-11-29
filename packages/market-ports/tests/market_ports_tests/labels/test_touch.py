"""labels.touch: first touch, signal excursions and the aggregate barrier outcome, on hand-built paths."""

from __future__ import annotations

import datetime as dt

import pytest

from market_ports.labels import Excursions, PathBar, barrier_outcome, first_touch, signal_excursions

T0 = dt.datetime(2026, 6, 15, 14, 0, tzinfo=dt.UTC)


def _path(specs: list[tuple[int, float | None, float | None]]) -> list[PathBar]:
    """specs: (minute offset, high, low) -> [(ts, high, low)]."""
    return [(T0 + dt.timedelta(minutes=m), hi, lo) for m, hi, lo in specs]


# -- first_touch ----------------------------------------------------------------------------------


def test_first_touch_minute_counts_from_the_first_path_bar() -> None:
    # ref 100, up favourable, barrier 0.15%: bar1 +0.05% (no), bar2 +0.20% (touch)
    path = _path([(1, 100.05, 99.95), (2, 100.20, 100.0)])
    assert first_touch(100.0, 1, path, favorable_pct=0.15, adverse_pct=0.25) == 2


def test_first_touch_none_when_nothing_resolves() -> None:
    path = _path([(1, 100.05, 99.95), (2, 100.08, 99.93), (3, 100.10, 99.92)])
    assert first_touch(100.0, 1, path, favorable_pct=0.15, adverse_pct=0.25) is None
    assert first_touch(100.0, 1, [], favorable_pct=0.15, adverse_pct=0.25) is None
    assert first_touch(0.0, 1, path, favorable_pct=0.15, adverse_pct=0.25) is None


def test_first_touch_down_side_and_adverse_barrier() -> None:
    down = _path([(1, 100.02, 99.95), (2, 100.0, 99.80)])
    assert first_touch(100.0, -1, down, favorable_pct=0.15, adverse_pct=0.25) == 2
    # up favourable, but the DOWN (adverse) move reaches its barrier first
    adverse = _path([(1, 100.02, 99.70)])
    assert first_touch(100.0, 1, adverse, favorable_pct=0.15, adverse_pct=0.25) == 1


def test_first_touch_wider_barrier_waits() -> None:
    assert first_touch(100.0, 1, _path([(1, 100.20, 99.99)]), favorable_pct=0.35, adverse_pct=0.25) is None
    assert first_touch(100.0, 1, _path([(1, 100.40, 99.99)]), favorable_pct=0.35, adverse_pct=0.25) == 1


def test_first_touch_skips_a_bar_with_no_range() -> None:
    path = _path([(1, None, None), (3, 100.20, 100.0)])
    assert first_touch(100.0, 1, path, favorable_pct=0.15, adverse_pct=0.25) == 3


@pytest.mark.parametrize("side", [0, 2, -2])
def test_side_is_plus_or_minus_one(side: int) -> None:
    with pytest.raises(ValueError, match="side"):
        first_touch(100.0, side, [], favorable_pct=1.0, adverse_pct=1.0)
    with pytest.raises(ValueError, match="side"):
        signal_excursions(100.0, [], side)


# -- signal_excursions ----------------------------------------------------------------------------


def test_excursions_up_side() -> None:
    # ref 100; down to 98 (adverse 2%) then up to 103 (favourable 3%)
    path = _path([(0, 100.0, 99.0), (2, 100.0, 98.0), (5, 103.0, 100.0)])
    r = signal_excursions(100.0, path, 1)
    assert (r.mfe_pct, r.mae_pct) == pytest.approx((3.0, 2.0))
    # the first bar's high equals the ref (not past it), so the first favourable move is minute 5
    assert r.time_to_favorable_min == 5.0


def test_excursions_down_side_inverts() -> None:
    r = signal_excursions(100.0, _path([(0, 101.0, 97.0)]), -1)
    assert (r.mfe_pct, r.mae_pct) == pytest.approx((3.0, 1.0))
    assert r.time_to_favorable_min == 0.0


def test_excursions_epsilon_and_never_favourable() -> None:
    path = _path([(0, 100.05, 99.9), (4, 100.3, 99.9)])
    assert signal_excursions(100.0, path, 1, favorable_eps_pct=0.1).time_to_favorable_min == 4.0
    assert signal_excursions(100.0, _path([(0, 100.0, 99.0)]), 1).time_to_favorable_min is None


def test_excursions_unknown_is_none_never_zero() -> None:
    unknown = Excursions(None, None, None)
    assert signal_excursions(None, _path([(0, 1.0, 1.0)]), 1) == unknown
    assert signal_excursions(0.0, _path([(0, 1.0, 1.0)]), 1) == unknown
    assert signal_excursions(100.0, [], 1) == unknown


def test_excursions_tolerate_a_missing_side_of_a_bar() -> None:
    r = signal_excursions(100.0, _path([(0, None, 99.0), (1, 102.0, None)]), 1)
    assert (r.mfe_pct, r.mae_pct) == pytest.approx((2.0, 1.0))


# -- barrier_outcome ------------------------------------------------------------------------------


def test_barrier_outcome_every_branch() -> None:
    assert barrier_outcome(0.4, 0.2, tp_pct=0.3, sl_pct=0.5) == 1  # take-profit only
    assert barrier_outcome(0.1, 0.6, tp_pct=0.3, sl_pct=0.5) == -1  # stop only
    assert barrier_outcome(0.4, 0.6, tp_pct=0.3, sl_pct=0.5) is None  # both: order unknowable
    assert barrier_outcome(0.1, 0.1, tp_pct=0.3, sl_pct=0.5) == 0  # neither: censored
    assert barrier_outcome(None, 0.1, tp_pct=0.3, sl_pct=0.5) is None
    assert barrier_outcome(0.4, None, tp_pct=0.3, sl_pct=0.5) is None
    assert barrier_outcome(0.4, 0.2, tp_pct=0.0, sl_pct=0.5) is None  # a barrier must be positive
    assert barrier_outcome(0.4, 0.2, tp_pct=0.3, sl_pct=-1.0) is None
