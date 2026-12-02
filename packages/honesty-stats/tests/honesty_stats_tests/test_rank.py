"""rank: rank correlation, its t statistic, the selection bar and Fisher's difference test."""

from __future__ import annotations

import math
import random

import pytest
from scipy import stats

from honesty_stats import rank


def test_spearman_perfect_anti_and_monotone() -> None:
    assert rank.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert rank.spearman([1, 2, 3, 4], [40, 30, 20, 10]) == -1.0
    assert rank.spearman([1, 2, 3, 4], [1, 4, 9, 16]) == 1.0


def test_spearman_agrees_with_scipy_on_ties() -> None:
    rng = random.Random(5)
    xs = [float(rng.randint(0, 5)) for _ in range(60)]
    ys = [x + rng.gauss(0, 2) for x in xs]
    assert rank.spearman(xs, ys) == pytest.approx(float(stats.spearmanr(xs, ys).statistic), abs=1e-12)


def test_spearman_refuses_what_it_cannot_measure() -> None:
    assert rank.spearman([1, 1, 1], [1, 2, 3]) is None
    assert rank.spearman([1], [2]) is None
    assert rank.spearman([1, 2], [1, 2, 3]) is None
    assert rank.spearman([1.0, math.nan], [1.0, 2.0]) is None


def test_weighted_spearman_unit_weights_is_spearman_and_weights_move_the_estimate() -> None:
    xs = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    ys = [1.0, 3.0, 2.0, 5.0, 4.0, 0.0]
    assert rank.weighted_spearman(xs, ys, [1.0] * 6) == rank.spearman(xs, ys)
    down = rank.weighted_spearman(xs, ys, [1.0, 1.0, 1.0, 1.0, 1.0, 0.01])
    assert down is not None
    assert down > rank.spearman(xs, ys)  # type: ignore[operator]
    assert rank.weighted_spearman(xs, ys, [0.0] * 6) is None
    assert rank.weighted_spearman(xs, ys, [1.0]) is None
    assert rank.weighted_spearman([1.0, 1.0], [1.0, 2.0], [1.0, 1.0]) is None


def test_corr_tstat_grows_with_n_and_caps_near_one() -> None:
    small = rank.corr_tstat(0.3, 10)
    big = rank.corr_tstat(0.3, 200)
    assert small is not None
    assert big is not None
    assert big > small
    assert rank.corr_tstat(-0.3, 200) == -big
    assert rank.corr_tstat(0.9999, 50) == rank.corr_tstat(rank.R_CAP, 50)
    assert rank.corr_tstat(None, 50) is None
    assert rank.corr_tstat(0.3, 2) is None


def test_corr_min_n_inverts_the_t_statistic() -> None:
    assert rank.corr_min_n(0.5) == pytest.approx(14.0)  # 2 + 4 * 0.75 / 0.25
    n = rank.corr_min_n(0.2, z=2.5)
    assert n is not None
    assert rank.corr_tstat(0.2, n) == pytest.approx(2.5)
    assert rank.corr_min_n(0.0) is None
    assert rank.corr_min_n(None) is None


def test_two_sided_p_is_the_student_t_tail() -> None:
    assert rank.two_sided_p(None, 30) is None
    assert rank.two_sided_p(2.0, None) is None
    assert rank.two_sided_p(2.0, 0) is None
    assert rank.two_sided_p(0.0, 30) == pytest.approx(1.0)
    p = rank.two_sided_p(-2.5, 30)
    assert p is not None
    assert p == pytest.approx(2 * stats.t.sf(2.5, 30))
    assert p > math.erfc(2.5 / math.sqrt(2.0))  # fatter than the normal's


def test_expected_max_corr_grows_with_trials_and_shrinks_with_evidence() -> None:
    bar_10 = rank.expected_max_corr(10, 50)
    bar_1000 = rank.expected_max_corr(1000, 50)
    assert bar_10 is not None
    assert bar_1000 is not None
    assert bar_1000 > bar_10
    assert rank.expected_max_corr(1, 50) == 0.0
    assert rank.expected_max_corr(100, 200) < rank.expected_max_corr(100, 50)  # type: ignore[operator]
    assert rank.expected_max_corr(0, 50) is None
    assert rank.expected_max_corr(100, 2) is None


def test_fisher_z_test_closed_form_and_guards() -> None:
    got = rank.fisher_z_test(0.3, 103.0, -0.3, 103.0)
    assert got is not None
    z, p = got
    assert z == pytest.approx(2 * math.atanh(0.3) / math.sqrt(2 / 100))
    assert p == pytest.approx(2 * stats.norm.sf(abs(z)))
    assert rank.fisher_z_test(None, 50, 0.1, 50) is None
    assert rank.fisher_z_test(0.1, 3.0, 0.1, 50) is None
    assert rank.fisher_z_test(1.0, 50, 0.1, 50) is None


def test_a_fractional_trial_count_still_raises_the_bar() -> None:
    bar = rank.expected_max_corr(1.9, 50)
    assert bar is not None
    assert bar > 0.0


def test_non_finite_inputs_are_unknown() -> None:
    nan = math.nan
    assert rank.corr_tstat(nan, 50) is None
    assert rank.corr_tstat(0.3, nan) is None
    assert rank.fisher_z_test(nan, 50, 0.1, 50) is None
    assert rank.fisher_z_test(0.1, 50, 0.1, math.inf) is None
    assert rank.expected_max_corr(nan, 50) is None
    assert rank.expected_max_corr(10, nan) is None
    assert rank.two_sided_p(nan, 30) is None
    assert rank.two_sided_p(2.0, math.inf) is None


def test_sign_rank_agreement_counts_signs_and_ranks_paired_items() -> None:
    got = rank.sign_rank_agreement([1.0, -1.0, 2.0, None, 0.5], [2.0, 1.0, 3.0, 4.0, 0.1])
    assert got is not None
    assert (got.n, got.n_sign_agree) == (4, 3)
    assert got.sign_agree == 0.75
    assert got.spearman == pytest.approx(stats.spearmanr([1.0, -1.0, 2.0, 0.5], [2.0, 1.0, 3.0, 0.1]).statistic)


def test_sign_rank_agreement_unknowns_and_degenerate_cases() -> None:
    assert rank.sign_rank_agreement([1.0, None], [None, 1.0]) is None
    two = rank.sign_rank_agreement([1.0, -1.0], [1.0, 1.0])
    assert two is not None and two.spearman is None
    flat = rank.sign_rank_agreement([1.0, 2.0, 3.0], [5.0, 5.0, 5.0])
    assert flat is not None and flat.spearman is None
    with pytest.raises(ValueError, match="zip"):
        rank.sign_rank_agreement([1.0], [1.0, 2.0])
