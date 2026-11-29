"""pbo: a dominant configuration scores low PBO, noise scores near one half."""

from __future__ import annotations

import random

from honesty_stats import pbo


def test_a_dominant_configuration_has_no_overfitting() -> None:
    matrix = []
    for i in range(24):
        wobble = 0.05 * ((i % 3) - 1)  # enough variation for a defined Sharpe ratio
        matrix.append([1.0 + wobble, 0.0 + wobble, -1.0 + wobble])
    res = pbo.cscv_pbo(matrix, s_blocks=4)
    assert res["n_configs"] == 3
    assert res["n_combos"] == 6  # C(4, 2)
    assert res["pbo"] == 0.0
    assert res["prob_loss"] == 0.0


def test_a_constant_winner_reads_the_complementary_halves_identity() -> None:
    # A stationary series (iid, no decay, nothing to overfit) with a constant winner scores a slope
    # near -1: on complementary halves of one sample mean_OOS = 2 * mean_total - mean_IS when the
    # same configuration wins every split. A modal share near 1 is the tell.
    rng = random.Random(7)
    base = [rng.gauss(0.05, 0.5) for _ in range(200)]
    matrix = [[base[i] - 0.02 * j for j in range(5)] for i in range(200)]
    res = pbo.cscv_pbo(matrix, s_blocks=10)
    assert res["pbo"] == 0.0
    assert res["n_star_modal_share"] == 1.0
    assert res["slope"] is not None and res["slope"] < -0.9


def test_noise_scores_near_one_half() -> None:
    rng = random.Random(42)
    matrix = [[rng.gauss(0.0, 1.0) for _ in range(8)] for _ in range(120)]
    res = pbo.cscv_pbo(matrix, s_blocks=10)
    assert res["n_combos"] == 252  # C(10, 5)
    assert res["pbo"] is not None and 0.3 < res["pbo"] < 0.7
    assert res["n_star_modal_share"] is not None and res["n_star_modal_share"] < 0.9


def test_degenerate_inputs_return_none() -> None:
    assert pbo.cscv_pbo([], s_blocks=4)["pbo"] is None
    assert pbo.cscv_pbo([[]], s_blocks=4)["n_configs"] == 0
    assert pbo.cscv_pbo([[1.0], [2.0], [3.0], [4.0]], s_blocks=4)["pbo"] is None  # one configuration
    assert pbo.cscv_pbo([[1.0, 2.0]] * 12, s_blocks=5)["s_blocks"] == 4  # odd S floored to even
    flat = pbo.cscv_pbo([[1.0, 2.0]] * 12, s_blocks=4)  # no Sharpe ratio defined anywhere
    assert flat["pbo"] is None and flat["n_combos"] == 0


def test_short_halves_and_an_undefined_winner_are_skipped() -> None:
    rng = random.Random(1)
    matrix = [[rng.gauss(0, 1), rng.gauss(0, 1)] for _ in range(4)]
    assert pbo.cscv_pbo(matrix, s_blocks=2, embargo_rows=1)["n_combos"] == 0  # one row per half
    # column 0 is flat in the first half, column 1 in the second: some splits have no OOS Sharpe
    rows = [[0.0, 1.0], [0.0, 1.0], [0.0, 1.0], [0.0, 1.0], [1.0, 0.0], [3.0, 2.0], [-1.0, 4.0], [2.0, 0.5]]
    res = pbo.cscv_pbo(rows, s_blocks=4)
    assert 0 < res["n_combos"] < 6


def test_block_rows_and_avg_rank() -> None:
    blocks = pbo.block_rows(23, 4)
    assert [len(b) for b in blocks] == [6, 6, 6, 5]
    assert [r for b in blocks for r in b] == list(range(23))
    assert pbo.avg_rank([1.0, 2.0, 2.0, 4.0], 1) == 2.5
    assert pbo.avg_rank([5.0, 6.0, 7.0], 0) == 1.0
