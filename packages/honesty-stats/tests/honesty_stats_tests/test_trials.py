"""trials: Galwey's effective number of independent trials."""

from __future__ import annotations

import random

import pytest

from honesty_stats.trials import effective_trials


def test_identical_trials_collapse_to_one() -> None:
    rng = random.Random(1)
    base = [rng.gauss(0, 1) for _ in range(80)]
    assert effective_trials([list(base) for _ in range(5)]) == pytest.approx(1.0, abs=0.05)


def test_uncorrelated_trials_approach_m() -> None:
    rng = random.Random(2)
    assert effective_trials([[rng.gauss(0, 1) for _ in range(300)] for _ in range(5)]) > 3.5


def test_correlated_rescalings_fall_between_one_and_m() -> None:
    rng = random.Random(3)
    base = [rng.gauss(0, 1) for _ in range(120)]
    cols = [[m * base[i] + 0.15 * rng.gauss(0, 1) for i in range(120)] for m in (1.0, 0.67, 1.5, 2.0, 0.0)]
    assert 1.0 <= effective_trials(cols) < 5.0


def test_a_constant_trial_is_uncorrelated_not_nan() -> None:
    rng = random.Random(4)
    base = [rng.gauss(0, 1) for _ in range(50)]
    # two copies plus a constant series: the spectrum {2, 1, 0}, (sqrt(2) + 1)^2 / 3 (the zero
    # eigenvalue lands near 1e-16, whose square root moves the result by about 1e-8)
    assert effective_trials([base, list(base), [1.0] * 50]) == pytest.approx((2**0.5 + 1) ** 2 / 3, abs=1e-6)
    assert effective_trials([[1.0] * 10, [2.0] * 10]) == pytest.approx(2.0)


def test_the_galwey_form_on_a_known_spectrum() -> None:
    # two trials at correlation r: eigenvalues 1 +- r, M_eff = (sqrt(1+r) + sqrt(1-r))^2 / 2
    cols = [[1.0, 2.0, 3.0, 4.0], [1.0, 3.0, 2.0, 4.0]]
    r = 0.8
    assert effective_trials(cols) == pytest.approx((((1 + r) ** 0.5 + (1 - r) ** 0.5) ** 2) / 2)


def test_guards() -> None:
    assert effective_trials([[1.0, 2.0]]) == 1.0
    assert effective_trials([[1.0], [2.0]]) == 2.0
    assert effective_trials([]) == 1.0
