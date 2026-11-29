from __future__ import annotations

import math

import pytest
from scipy import stats

from honesty_stats import proportions as pr


def statistics_sd(xs: list[float]) -> float:
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def test_z_two_sided_is_the_normal_quantile() -> None:
    for alpha in (0.5, 0.05, 0.001):
        assert pr.z_two_sided(alpha) == pytest.approx(stats.norm.ppf(1 - alpha / 2), rel=1e-12)
    for bad in (0.0, 1.0, -0.1):
        with pytest.raises(ValueError, match="alpha out of range"):
            pr.z_two_sided(bad)


def test_lift_is_the_unpooled_wald_comparison() -> None:
    got = pr.two_prop_lift(30, 50, 100, 250, alpha=0.1)
    assert got is not None
    p1, p0 = 0.6, 0.4
    se = math.sqrt(p1 * (1 - p1) / 50 + p0 * (1 - p0) / 250)
    z = stats.norm.ppf(0.95)
    assert (got.rate, got.base_rate, got.n, got.base_n, got.alpha) == (p1, p0, 50, 250, 0.1)
    assert got.lift == pytest.approx(0.2)
    assert got.lo == pytest.approx(0.2 - z * se)
    assert got.hi == pytest.approx(0.2 + z * se)
    assert got.p_one_sided == pytest.approx(stats.norm.sf(0.2 / se), rel=1e-10)


def test_pools_at_the_edges_keep_a_finite_z() -> None:
    got = pr.two_prop_lift(10, 10, 0, 20)
    assert got is not None and got.lift == 1.0 and got.p_one_sided == 0.0
    flat = pr.two_prop_lift(0, 10, 0, 20)
    assert flat is not None and flat.p_one_sided == 0.5


@pytest.mark.parametrize("case", [(0, 0, 1, 5), (1, 5, 0, 0), (6, 5, 1, 5), (1, 5, -1, 5)])
def test_no_comparison_without_both_pools(case: tuple[int, int, int, int]) -> None:
    assert pr.two_prop_lift(*case) is None


def test_lift_counts_are_integers() -> None:
    with pytest.raises(TypeError):
        pr.two_prop_lift(2.5, 10, 1, 10)  # type: ignore[arg-type]


def test_sentinel_bar_is_deterministic_and_a_percentile() -> None:
    lifts = [0.01, -0.02, 0.03, 0.0, 0.05]
    assert pr.sentinel_bar(lifts) == pr.sentinel_bar(list(lifts))
    many = [i / 100.0 for i in range(-20, 21)]
    assert pr.sentinel_bar(many, seed="a") != pr.sentinel_bar(many, seed="b")
    lo, hi = pr.sentinel_bar(lifts, pctile=0.0), pr.sentinel_bar(lifts, pctile=100.0)
    assert lo is not None and hi is not None and min(lifts) <= lo <= hi <= max(lifts)
    assert pr.sentinel_bar([0.2], boot=1) == 0.2


@pytest.mark.parametrize("n", [2, 4, 8, 16, 64, 12, 3])
def test_sentinel_bar_resamples_at_every_size(n: int) -> None:
    lifts = [i / n for i in range(n)]
    mean = sum(lifts) / n
    se = statistics_sd(lifts) / math.sqrt(n)
    bar = pr.sentinel_bar(lifts)
    assert bar is not None and bar - mean > 1.2 * se  # about 1.645 se above the mean, never on it


def test_sentinel_bar_refuses() -> None:
    assert pr.sentinel_bar([]) is None
    assert pr.sentinel_bar([0.1, math.nan]) is None
    with pytest.raises(ValueError, match="pctile"):
        pr.sentinel_bar([0.1], pctile=101.0)
    with pytest.raises(ValueError, match="boot"):
        pr.sentinel_bar([0.1], boot=0)
    with pytest.raises(TypeError):
        pr.sentinel_bar([0.1], boot=2.0)  # type: ignore[arg-type]
