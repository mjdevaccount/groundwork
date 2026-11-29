from __future__ import annotations

import math
import random
from typing import Any

import numpy as np
import pytest
from scipy import stats

from honesty_stats import sequential as sq


def test_llr_is_the_binomial_log_likelihood_ratio() -> None:
    for w, f, p1, p0 in ((7, 3, 0.6, 0.5), (0, 12, 0.7, 0.4), (25, 25, 0.55, 0.5)):
        want = stats.binom.logpmf(w, w + f, p1) - stats.binom.logpmf(w, w + f, p0)
        assert sq.sprt_llr(w, f, p1, p0) == pytest.approx(want, rel=1e-12, abs=1e-12)


def test_counts_are_integers_never_floored() -> None:
    with pytest.raises(TypeError):
        sq.sprt_llr(3.7, 2, 0.6)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        sq.mde_rate(10.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        sq.look_reached(50, (50.0,))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="wins must be >= 0"):
        sq.sprt_llr(-1, 2, 0.6)
    with pytest.raises(ValueError, match="min_n must be >= 0"):
        sq.sprt(1, 2, p1=0.6, min_n=-1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"p1": 1.0},
        {"p1": 0.6, "p0": 0.0},
        {"p1": 0.5},
        {"p1": 0.6, "alpha": 0.0},
        {"p1": 0.6, "alpha": 0.6, "beta": 0.4},
    ],
)
def test_parameters_outside_their_range_raise(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - each case names a different parameter
        sq.sprt(5, 5, **kwargs)


def test_decisions_and_wald_boundaries() -> None:
    a, b = 0.10, 0.10
    lower, upper = math.log(b / (1 - a)), math.log((1 - b) / a)
    assert sq.sprt(30, 10, p1=0.6, alpha=a, beta=b).decision == "accept_h1"
    assert sq.sprt(8, 25, p1=0.6, alpha=a, beta=b).decision == "accept_h0"
    mid = sq.sprt(10, 10, p1=0.6, alpha=a, beta=b)
    assert (mid.decision, mid.lower, mid.upper, mid.n) == ("continue", lower, upper, 20)
    early = sq.sprt(0, 10, p1=0.6, alpha=a, beta=b, min_n=12)  # past the H0 line, but too few trials
    assert early.decision == "continue" and early.llr < lower
    assert sq.sprt(0, 12, p1=0.6, alpha=a, beta=b, min_n=12).decision == "accept_h0"


def test_a_null_challenger_is_accepted_as_null_at_the_stated_rate() -> None:
    rng = random.Random(1)
    wrongly_kept = 0
    for _ in range(2000):
        w = f = 0
        while (d := sq.sprt(w, f, p1=0.6, alpha=0.10, beta=0.10).decision) == "continue":
            w, f = (w + 1, f) if rng.random() < 0.5 else (w, f + 1)
        wrongly_kept += d == "accept_h1"
    assert wrongly_kept / 2000 < 0.10  # Wald's bound on alpha


def test_mde_rate() -> None:
    assert sq.mde_rate(1) is None
    assert sq.mde_rate(100) == pytest.approx(0.5 + 1.645 * 0.05)
    assert sq.mde_rate(2, z=10.0) == 1.0
    assert sq.mde_rate(100, z=1.0, p0=0.2) == pytest.approx(0.2 + math.sqrt(0.16 / 100))
    for z in (0.0, -1.645, math.nan, math.inf):
        with pytest.raises(ValueError, match="z must be"):
            sq.mde_rate(100, z=z)


def test_counts_come_back_as_plain_ints() -> None:
    got = sq.sprt(np.int64(30), np.int64(10), p1=0.6)  # type: ignore[arg-type]
    assert type(got.n) is int and got.n == 40


def test_look_reached_takes_the_largest_boundary_in_any_order() -> None:
    assert sq.look_reached(49, (50, 100)) is None
    assert sq.look_reached(150, (200, 50, 100)) == 100
    assert sq.look_reached(10, ()) is None


def test_cusum_accumulates_a_shortfall_only() -> None:
    assert sq.cusum_below([], 0.0, 1.0) == 0.0
    assert sq.cusum_below([2.0, 3.0, 1.0], 0.0, 1.0) == 0.0
    # (0 - -2)/1 - 0.5 = 1.5, then 1.5 + (0 - 0)/1 - 0.5 = 1.0, then max(0, 1.0 + (0 - 3) - 0.5) = 0
    assert sq.cusum_below([-2.0, 0.0, 3.0], 0.0, 1.0) == 0.0
    assert sq.cusum_below([-2.0, 0.0], 0.0, 1.0) == pytest.approx(1.0)
    assert sq.cusum_below([-1.0], 1.0, 2.0, k=0.0) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("xs", "target", "sigma", "k"),
    [
        ([1.0], 0.0, 0.0, 0.5),
        ([1.0], 0.0, math.nan, 0.5),
        ([1.0], math.inf, 1.0, 0.5),
        ([1.0], 0.0, 1.0, math.nan),
        ([1.0, math.nan], 0.0, 1.0, 0.5),
    ],
)
def test_cusum_is_unknown_on_a_bad_input(xs: list[float], target: float, sigma: float, k: float) -> None:
    assert sq.cusum_below(xs, target, sigma, k) is None
