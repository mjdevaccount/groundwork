"""shrinkage: direction of the pull, the moment estimators' ceilings, unknowns, the estimator protocol."""

from __future__ import annotations

import math

import pytest

from learn_kit.shrinkage import Cell, HierarchicalShrinkage, beta_binomial_strength, normal_pseudo_count


def universe(extra: list[Cell] | None = None) -> list[Cell]:
    """One stratum, 30 units in two groups, rates spread around 0.5, a measured outcome."""
    rows = []
    for i in range(30):
        n = 200
        k = 70 + 4 * i  # rates 0.35 .. 0.93: real dispersion
        rows.append(Cell("s", "g1" if i < 15 else "g2", n, k, 0.001 * (i - 15) * n, 0.0001 * n * (1 + i)))
    return rows + (extra or [])


def test_a_tiny_unit_is_pulled_toward_its_group_and_a_big_one_keeps_its_rate() -> None:
    model = HierarchicalShrinkage().fit(
        universe([Cell("s", "g1", 3, 3, 0.0, 0.0), Cell("s", "g1", 50_000, 10_000, 0.0, 1.0)])
    )
    tiny, big = model.rate_[-2], model.rate_[-1]
    assert tiny is not None
    assert big is not None
    assert tiny < 0.9
    assert abs(big - 0.2) < 0.01
    prior = model.strata_["s"]
    assert 2.0 <= prior.strength < 500.0
    assert prior.pseudo <= 500.0


def test_no_group_shrinks_straight_to_the_stratum() -> None:
    model = HierarchicalShrinkage().fit(universe([Cell("s", None, 0, 0)]))
    assert model.rate_[-1] == model.strata_["s"].pool.rate  # no trials: the posterior is the prior
    assert model.mean_[-1] is None  # no outcome measured: no mean


def test_an_unknown_outcome_is_left_out_of_every_mean_but_counts_toward_the_rates() -> None:
    known = HierarchicalShrinkage().fit(universe())
    with_gap = HierarchicalShrinkage().fit(
        universe([Cell("s", "g1", 400, 200, None, None), Cell("s", "g2", 9, 3, math.nan, 1.0)])
    )
    assert with_gap.mean_[-2] is None
    assert with_gap.mean_[-1] is None
    assert with_gap.strata_["s"].pool.mean == known.strata_["s"].pool.mean  # its 400 trials dilute nothing
    assert with_gap.strata_["s"].pool.n == known.strata_["s"].pool.n + 409


def test_a_stratum_with_no_trials_leaves_everything_unknown() -> None:
    model = HierarchicalShrinkage().fit([Cell("z", "g", 0, 0), Cell("z", None, 0, 0)])
    assert model.rate_ == (None, None)
    assert model.mean_ == (None, None)
    assert model.groups_[("z", "g")].rate is None


def test_bad_strengths_raise() -> None:
    for lo, hi in ((-60.0, 500.0), (10.0, 5.0), (2.0, math.inf)):
        with pytest.raises(ValueError, match="strength_min"):
            HierarchicalShrinkage(strength_min=lo, strength_max=hi).fit(universe())


def test_a_mean_that_overflows_is_unknown() -> None:
    model = HierarchicalShrinkage().fit([Cell("s", None, 1, 0, 1e308, 0.0), Cell("s", None, 1, 1, 1e308, 0.0)])
    assert model.strata_["s"].pool.mean is None
    assert model.mean_ == (None, None)
    assert all(r is not None and 0.0 <= r <= 1.0 for r in model.rate_)  # the rates were never at risk


def test_the_moment_estimators_refuse_a_unit_with_no_trials() -> None:
    with pytest.raises(ValueError, match="trials > 0"):
        beta_binomial_strength([0, 5, 5], [0, 1, 2], lo=2, hi=500)
    with pytest.raises(ValueError, match="trials > 0"):
        normal_pseudo_count([0, 5, 5, 5], [0.0] * 4, [0.0] * 4, min_n=1, hi=500)
    assert normal_pseudo_count([30, 30, 30], [0.0, 30.0, 60.0], [0.0, 30.0, 120.0], min_n=20, hi=500) == 0.0


def test_bad_counts_raise() -> None:
    with pytest.raises(ValueError, match="0 <= k <= n"):
        HierarchicalShrinkage().fit([Cell("s", None, 3, 4)])
    with pytest.raises(ValueError, match="0 <= k <= n"):
        HierarchicalShrinkage().fit([Cell("s", None, -1, 0)])


def test_the_strength_is_the_ceiling_without_measurable_dispersion() -> None:
    assert beta_binomial_strength([10, 10], [5, 5], lo=2, hi=500) == 500  # fewer than 3 units
    assert beta_binomial_strength([10, 10, 10], [0, 0, 0], lo=2, hi=500) == 500  # pooled rate 0
    assert beta_binomial_strength([100, 100, 100], [50, 50, 50], lo=2, hi=500) == 500  # no spread
    assert beta_binomial_strength([100, 100, 100], [5, 50, 95], lo=2, hi=500) == 2  # huge spread: the floor


def test_the_pseudo_count_ceiling() -> None:
    assert normal_pseudo_count([1, 1, 1], [0.1, 0.2, 0.3], [0.01, 0.04, 0.09], min_n=1, hi=500) == 500  # no dof
    assert normal_pseudo_count([30, 30], [0.0, 3.0], [1.0, 1.0], min_n=20, hi=500) == 500  # two big units
    assert normal_pseudo_count([30, 30, 30], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0], min_n=20, hi=500) == 500  # no spread
    assert normal_pseudo_count([30, 30, 30], [0.0, 30.0, 60.0], [30.0, 60.0, 150.0], min_n=20, hi=500) < 2.0


def test_the_estimator_protocol() -> None:
    sklearn_base = pytest.importorskip("sklearn.base")
    model = HierarchicalShrinkage(min_n=30)
    assert model.get_params() == {"min_n": 30, "strength_min": 2.0, "strength_max": 500.0}
    assert sklearn_base.clone(model).get_params() == model.get_params()
    model.fit(universe(), None)
    assert len(model.rate_) == 30
