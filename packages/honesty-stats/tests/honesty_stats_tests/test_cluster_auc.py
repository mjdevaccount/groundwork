"""cluster_auc: the point estimate is the ordinary Mann-Whitney AUC; the interval resamples clusters."""

from __future__ import annotations

import random

import numpy as np
import pytest
from scipy.stats import mannwhitneyu

from honesty_stats.cluster_auc import MIN_CLUSTERS, auc, cluster_bootstrap_auc


def _tape(
    n_clusters: int, *, per: int = 20, signal: float = 1.0, seed: int = 1
) -> tuple[list[float], list[int], list[int]]:
    rng = random.Random(seed)
    p: list[float] = []
    y: list[int] = []
    c: list[int] = []
    for k in range(n_clusters):
        for _ in range(per):
            lab = rng.random() < 0.5
            p.append(rng.gauss(signal if lab else 0.0, 1.0))
            y.append(int(lab))
            c.append(k)
    return p, y, c


def test_the_point_estimate_is_the_mann_whitney_auc() -> None:
    p, y, c = _tape(12)
    b = cluster_bootstrap_auc(p, y, c)
    pos = [s for s, lab in zip(p, y, strict=True) if lab]
    neg = [s for s, lab in zip(p, y, strict=True) if not lab]
    want = mannwhitneyu(pos, neg).statistic / (len(pos) * len(neg))
    assert b["auc"] == pytest.approx(want, abs=1e-4)
    assert b["method"] == "cluster_bootstrap"
    assert b["n"] == len(p)
    assert b["n_clusters"] == 12


def test_ties_count_half() -> None:
    assert auc(np.array([0.5, 0.5]), np.array([1, 0])) == pytest.approx(0.5)


def test_no_interval_under_the_cluster_floor() -> None:
    p, y, c = _tape(MIN_CLUSTERS - 1, per=60)
    b = cluster_bootstrap_auc(p, y, c)
    assert b["auc"] is not None
    assert b["lo"] is None
    assert b["hi"] is None
    assert b["p_le_half"] is None


def test_a_real_signal_excludes_half() -> None:
    p, y, c = _tape(MIN_CLUSTERS + 4, signal=1.5)
    b = cluster_bootstrap_auc(p, y, c)
    assert b["lo"] <= b["auc"] <= b["hi"]
    assert b["lo"] > 0.5
    assert b["p_le_half"] < 0.05


def test_a_null_tape_straddles_half() -> None:
    p, y, c = _tape(20, signal=0.0, seed=7)
    b = cluster_bootstrap_auc(p, y, c)
    assert b["lo"] < 0.5 < b["hi"]


def test_copies_inside_a_cluster_do_not_narrow_the_band() -> None:
    p, y, c = _tape(15, per=4, signal=0.8, seed=3)
    one = cluster_bootstrap_auc(p, y, c)
    ten = cluster_bootstrap_auc(p * 10, y * 10, c * 10)
    assert (ten["hi"] - ten["lo"]) == pytest.approx(one["hi"] - one["lo"], abs=0.03)


def test_seeded_and_deterministic() -> None:
    p, y, c = _tape(12)
    assert cluster_bootstrap_auc(p, y, c) == cluster_bootstrap_auc(p, y, c)


def test_one_class_and_empty_samples_have_no_auc() -> None:
    b = cluster_bootstrap_auc([0.1, 0.2, 0.3], [1, 1, 1], [1, 2, 3])
    assert b["auc"] is None
    assert b["lo"] is None
    assert cluster_bootstrap_auc([], [], [])["auc"] is None


def test_mostly_unusable_draws_withhold_the_interval() -> None:
    # the one usable pair needs clusters 0 AND 1 in a draw (about 40% of draws hold both)
    p = [0.9, 0.1, *[0.5] * 10]
    y = [1, 0, *[1] * 10]
    strata = ["pair", "pair", *["rest"] * 10]
    b = cluster_bootstrap_auc(p, y, list(range(12)), n_boot=200, strata=strata)
    assert b["auc"] == 1.0
    assert b["lo"] is None
    assert b["n_boot"] == 0


def test_strata_form_pairs_only_within_a_stratum() -> None:
    p = np.array([0.1, 0.2, 0.1, 0.2, 0.8, 0.9, 0.8, 0.9])
    y = np.array([0, 1, 0, 1, 0, 1, 0, 1])
    flat = auc(p, y)
    strat = auc(p, y, np.array([0, 0, 0, 0, 1, 1, 1, 1]))
    assert flat is not None
    assert flat < 1.0
    assert strat == 1.0


def test_stratified_auc_is_pair_weighted() -> None:
    # stratum 0: 1 x 1 pairs at AUC 1; stratum 1: 3 x 3 at AUC 0 -> (1 + 0) / 10
    p = np.array([0.9, 0.1, 0.1, 0.1, 0.1, 0.9, 0.9, 0.9])
    y = np.array([1, 0, 1, 1, 1, 0, 0, 0])
    assert auc(p, y, np.array([0, 0, 1, 1, 1, 1, 1, 1])) == pytest.approx(0.1)


def test_a_stratified_interval_is_labelled() -> None:
    p, y, c = _tape(12, signal=1.0)
    b = cluster_bootstrap_auc(p, y, c, strata=[k % 3 for k in c])
    assert b["method"] == "stratified_cluster_bootstrap"
    assert b["lo"] is not None


def test_misaligned_inputs_raise() -> None:
    with pytest.raises(ValueError, match="must align"):
        cluster_bootstrap_auc([0.1, 0.2], [1], [1, 2])
    with pytest.raises(ValueError, match="must align"):
        cluster_bootstrap_auc([0.1, 0.2], [1, 0], [1, 2], strata=["a"])


def test_a_non_finite_score_withholds_the_auc_and_the_interval() -> None:
    p, y, c = _tape(12, seed=4)
    p[7] = float("nan")
    got = cluster_bootstrap_auc(p, y, c, n_boot=200)
    assert (got["auc"], got["lo"], got["hi"], got["p_le_half"]) == (None, None, None, None)
