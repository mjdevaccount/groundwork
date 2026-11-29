"""snooping: SPA, StepM and the MCS wrapper over K models graded on the same rows; the arch intervals."""

from __future__ import annotations

import random

import pytest

pytest.importorskip("arch")

from honesty_stats import dependence as dep
from honesty_stats import snooping as sn


def _cols(specs: list[tuple[float, float]], t: int, seed: int = 42) -> list[list[float]]:
    rng = random.Random(seed)
    return [[rng.gauss(mu, sd) for _ in range(t)] for mu, sd in specs]


def _ar1(n: int, phi: float, seed: int = 1) -> list[float]:
    rng = random.Random(seed)
    x = [rng.gauss(0.0, 1.0)]
    for _ in range(n - 1):
        x.append(phi * x[-1] + rng.gauss(0.0, 1.0))
    return x


def test_spa_rejects_when_a_model_clearly_beats_the_benchmark() -> None:
    r = sn.spa_test(_cols([(0.0, 1.0), (0.4, 1.0), (0.0, 1.0)], 80), ["bench", "x2", "x05"])
    assert r["available"] is True
    assert r["spa_pvalue"] < 0.05
    assert r["best_model"] == "x2"
    assert r["benchmark"] == "bench"


def test_spa_does_not_reject_when_all_are_equal() -> None:
    assert sn.spa_test(_cols([(0.1, 1.0)] * 3, 80), ["a", "b", "c"])["spa_pvalue"] > 0.10


def test_spa_is_deterministic_and_guarded() -> None:
    cols = _cols([(0.0, 1.0), (0.3, 1.0)], 60)
    assert sn.spa_test(cols, ["a", "b"]) == sn.spa_test(cols, ["a", "b"])
    assert sn.spa_test([[1.0] * 60, [1.0] * 60], ["a", "b"])["spa_pvalue"] == 1.0
    assert sn.spa_test([[1, 2, 3], [1, 2, 3]], ["a", "b"])["available"] is False
    assert sn.spa_test([[1.0] * 10], ["only"])["available"] is False


def test_mcs_shrinks_to_the_clear_winner() -> None:
    r = sn.model_confidence_set(_cols([(0.0, 1.0), (0.5, 1.0), (-0.2, 1.0)], 100), ["bench", "winner", "loser"])
    assert r["available"] is True
    assert r["mcs_labels"] == ["winner"]
    assert r["mcs_size"] == 1
    assert any(e["label"] == "loser" for e in r["eliminated"])


def test_mcs_keeps_all_when_indistinguishable() -> None:
    r = sn.model_confidence_set(_cols([(0.1, 1.0)] * 3, 80), ["a", "b", "c"])
    assert r["mcs_size"] == 3
    assert r["p_final"] > r["alpha"]


def test_mcs_is_deterministic_and_guarded() -> None:
    cols = _cols([(0.0, 1.0), (0.4, 1.0)], 60)
    assert sn.model_confidence_set(cols, ["a", "b"]) == sn.model_confidence_set(cols, ["a", "b"])
    assert sn.model_confidence_set([[1.0, 2.0]], ["a"])["available"] is False
    assert sn.model_confidence_set([], [])["available"] is False


def test_stepm_names_the_clear_winner_only() -> None:
    r = sn.stepm(_cols([(0.0, 1.0), (0.5, 1.0), (-0.3, 1.0)], 100), ["bench", "winner", "loser"])
    assert r["available"] is True
    assert "winner" in r["beats_benchmark"]
    assert "loser" not in r["beats_benchmark"]


def test_stepm_is_empty_when_nothing_beats_the_benchmark() -> None:
    assert sn.stepm(_cols([(0.1, 1.0)] * 3, 80), ["a", "b", "c"])["n_beats"] == 0


def test_stepm_is_deterministic_and_guarded() -> None:
    cols = _cols([(0.0, 1.0), (0.4, 1.0)], 60)
    assert sn.stepm(cols, ["a", "b"]) == sn.stepm(cols, ["a", "b"])
    assert sn.stepm([[1, 2, 3], [1, 2, 3]], ["a", "b"])["available"] is False


def test_stationary_interval_brackets_the_mean_and_is_seeded() -> None:
    xs = _ar1(200, 0.3)
    ci = dep.stationary_bootstrap_mean_ci(xs, n_boot=500)
    assert ci is not None
    assert ci[0] < sum(xs) / len(xs) < ci[1]
    assert ci == dep.stationary_bootstrap_mean_ci(xs, n_boot=500)


def test_stationary_interval_widens_under_positive_autocorrelation() -> None:
    iid = dep.stationary_bootstrap_mean_ci(_ar1(300, 0.0, seed=4), n_boot=500)
    persistent = dep.stationary_bootstrap_mean_ci(_ar1(300, 0.8, seed=4), n_boot=500)
    assert iid is not None
    assert persistent is not None
    assert persistent[1] - persistent[0] > iid[1] - iid[0]


def test_block_interval_flattens_blocks_in_order() -> None:
    blocks = [_ar1(20, 0.5, seed=s) for s in range(6)]
    flat = [x for b in blocks for x in b]
    assert dep.block_bootstrap_mean_ci([*blocks, []], n_boot=300) == dep.stationary_bootstrap_mean_ci(flat, n_boot=300)


def test_a_negative_benchmark_index_counts_from_the_end() -> None:
    cols = _cols([(0.4, 1.0), (0.0, 1.0), (0.0, 1.0)], 80)
    labels = ["x", "y", "bench"]
    for fn in (sn.spa_test, sn.stepm):
        neg = fn(cols, labels, benchmark_idx=-1, n_boot=200)
        assert neg == fn(cols, labels, benchmark_idx=2, n_boot=200)
        assert neg["benchmark"] == "bench"
    assert sn.spa_test(cols, labels, benchmark_idx=-1, n_boot=200)["best_model"] != "bench"
    with pytest.raises(IndexError):
        sn.spa_test(cols, labels, benchmark_idx=3)
