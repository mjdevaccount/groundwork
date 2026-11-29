from __future__ import annotations

import math
import random

import numpy as np
import pytest
from scipy import stats

from honesty_stats import separation as sep


def test_cohens_d_is_the_pooled_standardised_difference() -> None:
    rng = random.Random(5)
    pos = [rng.gauss(1.0, 1.0) for _ in range(30)]
    neg = [rng.gauss(0.0, 2.0) for _ in range(50)]
    pooled = (29 * np.var(pos, ddof=1) + 49 * np.var(neg, ddof=1)) / 78
    assert sep.cohens_d(pos, neg) == pytest.approx((np.mean(pos) - np.mean(neg)) / math.sqrt(pooled))


@pytest.mark.parametrize(
    ("pos", "neg"), [([1.0], [1.0, 2.0]), ([1.0, 2.0], [3.0]), ([1.0, 1.0], [2.0, 2.0]), ([1.0, math.inf], [1.0, 2.0])]
)
def test_cohens_d_is_unknown_when_undefined(pos: list[float], neg: list[float]) -> None:
    assert sep.cohens_d(pos, neg) is None


def test_separate_auc_is_the_mann_whitney_probability() -> None:
    pos, neg = [3.0, 2.0, 2.0, 5.0], [1.0, 2.0, 0.0]
    got = sep.separate("x", pos, neg)
    u = stats.mannwhitneyu(pos, neg).statistic
    assert got.auc == pytest.approx(u / 12)
    assert got.strength == pytest.approx(abs(u / 12 - 0.5))
    assert (got.feature, got.n_pos, got.n_neg, got.mean_pos, got.mean_neg) == ("x", 4, 3, 3.0, 1.0)


def test_separate_is_unknown_not_zero() -> None:
    empty = sep.separate("e", [], [1.0, 2.0])
    assert (empty.auc, empty.strength, empty.mean_pos, empty.cohens_d) == (None, None, None, None)
    assert empty.mean_neg == 1.5
    bad = sep.separate("n", [1.0, math.nan], [1.0, 2.0])
    assert (bad.auc, bad.mean_pos, bad.cohens_d, bad.strength) == (None, None, None, None)


def test_rank_features_puts_unknown_last() -> None:
    groups = {
        "none": ([], [1.0]),
        "flat": ([1.0, 1.0], [1.0]),
        "strong": ([5.0, 6.0], [0.0, 1.0]),
        "weak": ([1.0, 3.0], [2.0, 0.0]),
    }
    assert [s.feature for s in sep.rank_features(groups)] == ["strong", "weak", "flat", "none"]
