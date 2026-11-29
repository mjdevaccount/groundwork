"""`baseline`: the excess over an independence or placebo baseline, and its cluster interval."""

from __future__ import annotations

import random

import pytest

from honesty_stats.baseline import Excess, independence_excess, placebo_excess


def _labelled(seed: int, skill: float, n_clusters: int = 60) -> list[tuple[int, str, str, str, int]]:
    rng = random.Random(seed)
    cells = []
    for k in range(n_clusters):
        drift = 0.3 + 0.4 * rng.random()
        for _ in range(8):
            outcome = "a" if rng.random() < drift else "b"
            label = outcome if rng.random() < skill else ("a" if rng.random() < 0.8 else "b")
            cells.append((k, "s", label, outcome, 1))
    return cells


def test_no_items_is_none() -> None:
    assert independence_excess([]) is None
    assert independence_excess([("k", "s", "a", "a", 0)]) is None
    assert placebo_excess([]) is None
    assert placebo_excess([("k", "s", 0, 0, 4, 9)]) is None


def test_negative_or_impossible_counts_raise() -> None:
    with pytest.raises(ValueError, match="counts"):
        independence_excess([("k", "s", "a", "a", -1)])
    with pytest.raises(ValueError, match="counts"):
        placebo_excess([("k", "s", 2, 1, 0, 0)])
    with pytest.raises(ValueError, match="counts"):
        placebo_excess([("k", "s", 0, 1, 0, -3)])


def test_one_sided_labeller_has_zero_excess_whatever_the_drift() -> None:
    cells = [(k, "s", "a", "a" if k % 3 else "b", 2) for k in range(12)]
    got = independence_excess(cells, n_resamples=200)
    assert got is not None
    assert got.excess == pytest.approx(0.0, abs=1e-15)
    assert got.hit == pytest.approx(8 / 12)


def test_an_informed_labeller_beats_luck_and_an_uninformed_one_does_not() -> None:
    informed = independence_excess(_labelled(1, 0.5), n_resamples=500)
    luck = independence_excess(_labelled(2, 0.0), n_resamples=500)
    assert informed is not None and luck is not None
    assert informed.lo is not None and informed.lo > 0
    assert luck.lo is not None and luck.hi is not None and luck.lo < 0 < luck.hi


def test_too_few_clusters_has_no_interval() -> None:
    got = independence_excess([(k, "s", "a", "b", 1) for k in range(4)])
    assert got is not None and got.lo is None and got.hi is None
    got = independence_excess([(k, "s", "a", "b", 1) for k in range(4)], min_clusters=3, n_resamples=100)
    assert got is not None and got.lo is not None


def test_seeded_runs_repeat() -> None:
    cells = _labelled(3, 0.2)
    assert independence_excess(cells, seed=4, n_resamples=300) == independence_excess(cells, seed=4, n_resamples=300)


def test_placebo_without_placebo_trials_has_no_base() -> None:
    got = placebo_excess([(k, "s", 1, 1, 0, 0) for k in range(8)])
    assert got == Excess(n=8, clusters=8, hit=1.0, base=None, excess=None, lo=None, hi=None)


def test_placebo_base_pools_by_real_trials_over_strata_with_a_placebo() -> None:
    rows = [("k1", "x", 1, 1, 1, 4), ("k2", "x", 0, 1, 1, 4), ("k3", "y", 1, 1, 3, 4), ("k4", "z", 1, 1, 0, 0)]
    got = placebo_excess(rows)
    assert got is not None
    # x: base 2/8 over 2 real trials, y: 3/4 over 1; z has no placebo and sits out of the base
    assert got.base == pytest.approx((0.25 * 2 + 0.75 * 1) / 3)
    assert got.hit == pytest.approx(3 / 4)
    assert got.clusters == 4 and got.lo is None


def test_untried_items_still_count_their_cluster() -> None:
    rows = [(k, "s", 1, 1, 2, 4) for k in range(3)] + [(k, "s", 0, 0, 2, 4) for k in range(3, 6)]
    got = placebo_excess(rows, n_resamples=200)
    assert got is not None and got.n == 3 and got.clusters == 6
    # some resamples draw only untried clusters: their excess is undefined, so the interval is None
    assert got.lo is None and got.hi is None
