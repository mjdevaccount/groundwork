"""dependence: Bartlett effective counts and the stationary bootstrap's block length (core, no extra)."""

from __future__ import annotations

import math
import random

import pytest

from honesty_stats import dependence as dep


def ar1(n: int, phi: float, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    x = [rng.gauss(0.0, 1.0)]
    for _ in range(n - 1):
        x.append(phi * x[-1] + rng.gauss(0.0, 1.0))
    return x


RAMP = [float(i) for i in range(200)]
WHITE = [(-1.0) ** i for i in range(200)]


def test_effective_n_pair_uses_both_series_autocorrelation() -> None:
    assert dep.effective_n_pair(RAMP, RAMP, 0) == 200.0
    both = dep.effective_n_pair(RAMP, RAMP, 48)
    assert 1.0 <= both < 200.0
    # a persistent series against an anti-persistent one is about n fresh observations
    assert dep.effective_n_pair(RAMP, WHITE, 48) > 150.0
    assert dep.effective_n_pair(RAMP, RAMP[:100], 48) == 100.0
    assert dep.effective_n_pair([1.0, 2.0], [1.0, 2.0], 5) == 2.0
    assert dep.effective_n_pair([1.0] * 10, RAMP[:10], 5) == 10.0


def test_effective_n_mean_deflates_harder_than_the_squared_form() -> None:
    assert dep.effective_n_mean(RAMP, 0) == 200.0
    persistent = dep.effective_n_mean(RAMP, 48)
    assert 1.0 <= persistent < 200.0
    assert persistent <= dep.effective_n_pair(RAMP, RAMP, 48) + 1e-9
    assert dep.effective_n_mean(WHITE, 48) > 150.0
    assert dep.effective_n_mean([1.0, 2.0], 48) == 2.0
    assert dep.effective_n_mean([3.0] * 10, 4) == 10.0


def test_the_lag_window_is_capped_at_n_minus_one() -> None:
    xs = ar1(6, 0.5)
    assert dep.effective_n_mean(xs, 100) == dep.effective_n_mean(xs, 5)


def test_optimal_block_length_is_about_one_for_iid_and_grows_with_persistence() -> None:
    assert dep.optimal_block_length(ar1(400, 0.0, seed=2)) < 3.0
    assert dep.optimal_block_length(ar1(400, 0.9, seed=2)) > dep.optimal_block_length(ar1(400, 0.3, seed=2))
    assert dep.optimal_block_length([1.0, 2.0, 3.0]) == 1.0
    assert dep.optimal_block_length([2.0] * 20) == 1.0


def test_optimal_block_length_is_one_where_the_spectral_estimate_vanishes() -> None:
    # R(0) + 2 R(1) = 0 on this series, so the flat-top long-run variance D is exactly 0
    assert dep.optimal_block_length([1.0, -1.0, 0.0, 0.0]) == 1.0


def test_optimal_block_length_never_exceeds_n() -> None:
    for seed in range(5):
        xs = ar1(12, 0.99, seed=seed)
        assert 1.0 <= dep.optimal_block_length(xs) <= 12.0


def test_the_bootstraps_refuse_too_little_data_without_the_extra() -> None:
    assert dep.stationary_bootstrap_mean_ci([1.0]) is None
    assert dep.block_bootstrap_mean_ci([[1.0, 2.0], []]) is None


def test_optimal_block_length_is_deterministic() -> None:
    xs = ar1(150, 0.6)
    assert dep.optimal_block_length(xs) == pytest.approx(dep.optimal_block_length(list(xs)))


def test_a_non_finite_value_is_unknown_never_the_full_count() -> None:
    xs = [float(i % 7) for i in range(40)]
    xs[5] = math.nan
    ok = [float(i % 5) for i in range(40)]
    assert math.isnan(dep.effective_n_pair(xs, ok, 8))
    assert math.isnan(dep.effective_n_pair(ok, xs, 8))
    assert math.isnan(dep.effective_n_mean(xs, 8))
    assert math.isnan(dep.optimal_block_length(xs))
    assert dep.stationary_bootstrap_mean_ci(xs) is None
