"""sharpe: golden values hand-computed from the published formulae; MinTRL cross-checked to the
PerformanceAnalytics reference case (about 60)."""

from __future__ import annotations

import math
import random

import pytest
from scipy import stats

from honesty_stats import sharpe as ss


def test_sharpe_se_normal_bracket() -> None:
    sr, t = 0.2, 101.0  # g3 = 0, g4 = 3 -> bracket = 1 + 0.5 * SR^2
    assert ss.sharpe_se(sr, t) == pytest.approx(math.sqrt((1.0 + 0.5 * sr * sr) / (t - 1.0)))
    assert ss.sharpe_se(0.2, 1.0) is None  # T <= 1
    assert ss.sharpe_se(2.0, 50.0, g3=5.0, g4=1.0) is None  # bracket not positive


def test_psr_value() -> None:
    assert ss.psr(0.2, 101.0, 0.0) == pytest.approx(0.97615, abs=1e-3)  # z = 0.2 / 0.101 = 1.980
    assert ss.psr(0.2, 1.0) is None
    assert ss.psr(0.1, math.inf) is None  # the standard error underflows to 0.0


def test_expected_max_sharpe() -> None:
    s = [0.1, 0.2, 0.3, 0.4]
    assert ss.expected_max_sharpe(s) == pytest.approx(0.1359, abs=1e-3)  # V = 0.016667, N = 4
    assert ss.expected_max_sharpe([0.3], n_trials=1) is None  # fewer than 2 candidates
    assert ss.expected_max_sharpe([0.3, 0.3, 0.3]) == 0.0  # no variance
    assert ss.expected_max_sharpe(s, n_trials=1) == 0.0  # N = 1: no selection
    # an effective (fractional) count is not floored: 1.9 effective trials still deflate
    frac = ss.expected_max_sharpe(s, n_trials=1.9)
    assert frac is not None
    assert 0.0 < frac < ss.expected_max_sharpe(s, n_trials=2)  # type: ignore[operator]


def test_expected_max_sharpe_grows_with_n() -> None:
    s = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5]
    low, high = ss.expected_max_sharpe(s, n_trials=2), ss.expected_max_sharpe(s, n_trials=50)
    assert low is not None and high is not None and low < high


def test_deflated_sharpe() -> None:
    dsr = ss.deflated_sharpe(0.4, 101.0, [0.1, 0.2, 0.3, 0.4])
    assert dsr is not None and dsr > 0.99  # the winner dominates
    assert ss.deflated_sharpe(0.4, 101.0, [0.4]) is None  # SR0 undefined


def test_min_trl_psr_reference_case() -> None:
    # PerformanceAnalytics: SR = 2/sqrt(12), SR* = 1/sqrt(12), g3 = -0.72, g4 = 5.78 -> about 60
    trl = ss.min_trl_psr(2 / math.sqrt(12), 1 / math.sqrt(12), alpha=0.05, g3=-0.72, g4=5.78)
    assert trl is not None and round(trl) == 60
    assert trl == pytest.approx(59.9, abs=0.3)


def test_min_trl_psr_undefined_at_or_below_the_benchmark() -> None:
    assert ss.min_trl_psr(0.1, 0.2) is None
    assert ss.min_trl_psr(0.2, 0.2) is None


def test_min_trl_psr_is_none_where_the_standard_error_is() -> None:
    # The bracket 1 - 3*2 + (2/4)*4 = -3: no standard error, so no length (it used to return -1.03).
    assert ss.sharpe_se(2.0, 100.0, g3=3.0, g4=3.0) is None
    assert ss.min_trl_psr(2.0, 0.0, g3=3.0, g4=3.0) is None


def test_sharpe_and_moments() -> None:
    assert ss.sharpe([1.0, 1.0, 1.0]) is None
    assert ss.sharpe([1.0]) is None
    assert ss.sharpe([0.1, 0.2, -0.1, 0.3, 0.0]) == pytest.approx(0.1 / math.sqrt(0.025))  # ddof = 1
    g3, g4 = ss.skew_kurt([-2.0, -1.0, 0.0, 1.0, 2.0])
    assert abs(g3) < 1e-9  # symmetric
    assert 1.5 < g4 < 2.5  # platykurtic (full kurtosis, normal = 3)
    assert ss.skew_kurt([1.0]) == (0.0, ss.GAUSS_KURT)
    assert ss.skew_kurt([2.0, 2.0]) == (0.0, ss.GAUSS_KURT)


def test_skew_kurt_matches_scipy_biased_moments() -> None:
    rng = random.Random(9)
    xs = [rng.expovariate(1.0) for _ in range(200)]
    g3, g4 = ss.skew_kurt(xs)
    assert g3 == pytest.approx(float(stats.skew(xs, bias=True)), rel=1e-10)
    assert g4 == pytest.approx(float(stats.kurtosis(xs, fisher=False, bias=True)), rel=1e-10)


def _gate_fixture() -> tuple[list[float], list[float]]:
    rng = random.Random(3)
    series = [0.04 + rng.expovariate(1 / 0.3) - 0.3 for _ in range(120)]  # skewed, thin mean
    trials = [ss.sharpe([rng.gauss(0, 0.3) for _ in range(120)]) for _ in range(20)]
    return series, [t for t in trials if t is not None]


def test_gate_candidate_goldens() -> None:
    series, trials = _gate_fixture()
    assert ss.gate_candidate(series, trials) == {
        "sharpe": 0.2443,
        "sr0": 0.1459,
        "n_trials": 20,
        "dsr": 0.9133,
        "passes_dsr": False,
    }
    # one trial = no selection: SR0 is 0, so only the PSR(0) of the series remains
    assert ss.gate_candidate(series, trials[:1]) == {
        "sharpe": 0.2443,
        "sr0": 0.0,
        "n_trials": 1,
        "dsr": 0.9996,
        "passes_dsr": True,
    }
    assert ss.gate_candidate([0.1], trials)["dsr"] is None  # undefined Sharpe ratio -> no DSR


def test_gate_separates_a_strong_series_from_noise() -> None:
    rng = random.Random(0)
    strong = [0.4 + rng.gauss(0, 0.2) for _ in range(200)]
    noise = [rng.gauss(0, 0.2) for _ in range(200)]
    assert ss.gate_candidate(strong, [0.0, 0.1])["passes_dsr"] is True
    dsr = ss.gate_candidate(noise, [0.0, 0.1])["dsr"]
    assert dsr is not None and dsr < 0.5
