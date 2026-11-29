"""basic: each function held to the closed form it replaced, and to its None / error contract."""

from __future__ import annotations

import math
import random
import statistics

import pytest

from honesty_stats import basic

_RNG = random.Random(20260925)
_NS = (1, 2, 3, 5, 10, 29, 30, 31, 100, 865)


def _closed_form_wilson(k: int, n: int, z: float) -> tuple[float, float]:
    p, z2 = k / n, z * z
    d = 1.0 + z2 / n
    c = (p + z2 / (2 * n)) / d
    h = (z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))) / d
    return c - h, c + h


@pytest.mark.parametrize("z", [1.96, 1.645, 1.28])
def test_wilson_matches_the_closed_form(z: float) -> None:
    for n in _NS:
        for k in sorted({0, 1, n // 3, n // 2, n - 1, n} & set(range(n + 1))):
            got = basic.wilson(k, n, z)
            assert got is not None
            want = _closed_form_wilson(k, n, z)
            assert abs(got[0] - want[0]) < 1e-12 and abs(got[1] - want[1]) < 1e-12


@pytest.mark.parametrize(("hits", "n", "z"), [(5, 3, 1.96), (-1, 5, 1.96), (2.7, 5, 1.96), (2, 5, 40.0)])
def test_wilson_refuses_what_binomtest_would_turn_into_nan(hits: float, n: int, z: float) -> None:
    with pytest.raises(ValueError, match="wilson: "):
        basic.wilson(hits, n, z)  # type: ignore[arg-type]


def test_wilson_accepts_integral_float_counts_and_is_none_without_trials() -> None:
    assert basic.wilson(2.0, 5) == basic.wilson(2, 5)  # type: ignore[arg-type]
    assert basic.wilson(0, 0) is None and basic.wilson(0, -3) is None


def test_brier_is_the_weighted_mean_of_squares() -> None:
    for n in (1, 2, 10, 200):
        p = [_RNG.random() for _ in range(n)]
        y = [_RNG.randint(0, 1) for _ in range(n)]
        w = [_RNG.random() + 0.01 for _ in range(n)]
        assert basic.brier(p, y) == pytest.approx(sum((a - b) ** 2 for a, b in zip(p, y, strict=True)) / n, abs=1e-12)
        want = sum(wi * (a - b) ** 2 for wi, a, b in zip(w, p, y, strict=True)) / sum(w)
        assert basic.brier(p, y, w) == pytest.approx(want, abs=1e-12)
    assert basic.brier([0.3] * 3, [0, 0, 0]) == pytest.approx(0.09)  # one outcome class still scores
    assert basic.brier([0.5, 0.5], [True, False]) == pytest.approx(0.25)


def test_brier_is_none_on_unusable_input() -> None:
    assert basic.brier([], []) is None
    assert basic.brier([0.5], [1, 0]) is None
    assert basic.brier([0.5, 0.5], [1, 0], [0.0, 0.0]) is None
    assert basic.brier([0.5, 0.5], [1, 0], [1.0]) is None


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_brier_refuses_a_weight_that_is_not_finite(bad: float) -> None:
    with pytest.raises(ValueError, match="brier: every weight must be finite"):
        basic.brier([0.2, 0.8], [0, 1], [bad, 1.0])


@pytest.mark.parametrize(("scores", "y"), [([1.2], [1]), ([-0.1], [0]), ([math.nan], [1]), ([0.5], [2])])
def test_brier_refuses_a_value_that_is_not_a_probability_or_a_label(scores: list[float], y: list[int]) -> None:
    with pytest.raises(ValueError, match="brier: "):
        basic.brier(scores, y)


def test_mean_t_ci_uses_t_on_small_samples_and_converges_to_z() -> None:
    rs = [1.2, -0.8, 0.4, 2.1, -0.3]
    got = basic.mean_t_ci(rs)
    assert got is not None
    m, lo, hi = got
    se = math.sqrt(sum((x - m) ** 2 for x in rs) / 4 / 5)
    assert abs(m - sum(rs) / 5) < 1e-12
    assert abs((hi - lo) / 2 - 2.7764 * se) < 1e-3  # t at n = 5, not z = 1.96
    big = [_RNG.gauss(0.2, 1.0) for _ in range(5000)]
    got = basic.mean_t_ci(big)
    assert got is not None
    m2, lo2, hi2 = got
    se2 = math.sqrt(sum((x - m2) ** 2 for x in big) / 4999 / 5000)
    assert abs((hi2 - lo2) / 2 - 1.96 * se2) < 1e-2 * se2


def test_mean_t_ci_none_below_two_and_degenerate_without_spread() -> None:
    assert basic.mean_t_ci([]) is None and basic.mean_t_ci([0.7]) is None
    assert basic.mean_t_ci([0.5, 0.5, 0.5]) == (0.5, 0.5, 0.5)


def test_mean_sd_is_plain_sums_in_input_order() -> None:
    rng = random.Random(20261106)
    for n in (1, 2, 3, 7, 50, 400):
        xs = [rng.gauss(0.02, 0.9) for _ in range(n)]
        m = sum(xs) / n
        want = (m, math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0)
        assert basic.mean_sd(xs) == want  # ==, not approx
    with pytest.raises(ZeroDivisionError):
        basic.mean_sd([])


def test_sharpe_matches_statistics_at_both_ddofs() -> None:
    rng = random.Random(7)
    for _ in range(200):
        xs = [rng.gauss(0.01, 0.05) for _ in range(rng.randint(2, 60))]
        assert basic.sharpe(xs) == pytest.approx(statistics.mean(xs) / statistics.stdev(xs), rel=1e-12)
        assert basic.sharpe(xs, ddof=0) == pytest.approx(statistics.mean(xs) / statistics.pstdev(xs), rel=1e-12)


def test_sharpe_is_none_without_spread_or_points() -> None:
    assert basic.sharpe([]) is None
    assert basic.sharpe([0.3]) is None
    assert basic.sharpe([0.02] * 10) is None
    assert basic.sharpe([0.02] * 10, ddof=0) is None
    assert basic.sharpe([1e-200, 2e-200]) is None  # the values differ but the variance underflows to 0


def test_ols_slope() -> None:
    assert basic.ols_slope([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None  # no x spread
    assert basic.ols_slope([0.0, 1.0, 2.0], [1.0, 3.0, 5.0]) == 2.0
    assert basic.ols_slope([0.0, 1.0], [0.0, 1.0], min_n=3) is None
    assert basic.ols_slope([0.0, 1e-7], [0.0, 1.0], min_sxx=1e-12) is None
    with pytest.raises(ValueError, match="min_n must be >= 2"):
        basic.ols_slope([], [], min_n=0)
