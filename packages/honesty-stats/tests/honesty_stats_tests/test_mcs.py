"""mcs: the set must be able to say BOTH things (isolate a winner, keep ties), or it is decoration."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("arch")

from arch.bootstrap import SPA

from honesty_stats.mcs import arch_block_size, mcs, power_check

_BLOCKS = np.repeat(np.arange(40), 5)


def _matrix(means: list[float], *, sd: float = 0.30, idio: float = 0.03, seed: int = 7) -> np.ndarray:
    """Paired losses: shared per-row noise (cancels between columns) plus per-column noise."""
    rng = np.random.default_rng(seed)
    shared = rng.normal(0.0, sd, size=200)
    return np.column_stack([shared + m + rng.normal(0.0, idio, size=200) for m in means])


def test_a_dominant_model_is_isolated() -> None:
    rng = np.random.default_rng(7)
    good = -0.50 + rng.normal(0, 0.10, size=600)
    others = np.column_stack([rng.normal(0.0, 0.10, size=600) for _ in range(4)])
    res = mcs(np.column_stack([good, others]), ["good", "a", "b", "c", "d"], n_boot=400, seed=1)
    assert res.included == ["good"]
    assert set(res.excluded) == {"a", "b", "c", "d"}
    assert res.n_obs == 600
    assert res.n_blocks == 600
    assert res.reasons == []


def test_indistinguishable_models_all_survive() -> None:
    losses = np.random.default_rng(11).normal(0.0, 0.25, size=(400, 5))
    res = mcs(losses, list("abcde"), n_boot=400, seed=2)
    assert len(res.included) == 5
    assert res.excluded == []


def test_rows_are_resampled_by_block_not_by_row() -> None:
    """An edge that is entirely a between-block effect: 15 noisy observations dressed up as 600."""
    rng = np.random.default_rng(23)
    day = rng.normal(-0.10, 0.40, size=15)
    blocks = np.repeat(np.arange(15), 40)
    winner = np.repeat(day, 40) + rng.normal(0, 0.01, 600)
    null = rng.normal(0.0, 0.02, 600)
    losses = np.column_stack([winner, null])
    naive = mcs(losses, ["winner", "null"], n_boot=600, seed=6, block_len=1.0)
    honest = mcs(losses, ["winner", "null"], blocks=blocks, n_boot=600, seed=6)
    assert naive.n_blocks == 600
    assert honest.n_blocks == 15
    assert naive.included == ["winner"]
    assert set(honest.included) == {"winner", "null"}


def test_a_thin_sample_says_underpowered() -> None:
    losses = np.random.default_rng(31).normal(0.0, 0.2, size=(40, 4))
    res = mcs(losses, list("wxyz"), blocks=np.repeat(np.arange(8), 5), n_boot=300, seed=8)
    assert res.reasons
    assert "underpowered" in res.reasons[0]


def test_p_values_are_monotone_in_elimination_order() -> None:
    rng = np.random.default_rng(41)
    losses = np.column_stack([rng.normal(m, 0.15, size=400) for m in (-0.3, -0.1, 0.1, 0.4)])
    res = mcs(losses, ["best", "mid", "worse", "worst"], n_boot=400, seed=9)
    seq = [res.p_values[nm] for nm in res.excluded]
    assert seq == sorted(seq)


def test_identical_columns_are_one_model() -> None:
    rng = np.random.default_rng(5)
    a = rng.normal(0.0, 0.1, size=300)
    bad = rng.normal(0.5, 0.1, size=300)
    res = mcs(np.column_stack([a, a, bad]), ["a", "a_copy", "bad"], n_boot=300, seed=4)
    assert set(res.included) == {"a", "a_copy"}
    assert res.p_values["a"] == res.p_values["a_copy"]
    assert res.excluded == ["bad"]


def test_all_identical_columns_all_survive_at_p_one() -> None:
    col = np.random.default_rng(2).normal(size=(50, 1))
    res = mcs(np.hstack([col, col, col]), ["x", "y", "z"], n_boot=50)
    assert res.excluded == []
    assert res.p_values == {"x": 1.0, "y": 1.0, "z": 1.0}


def test_shape_and_finiteness_are_enforced_loudly() -> None:
    with pytest.raises(ValueError, match="NaN"):
        mcs(np.array([[0.1, np.nan], [0.2, 0.3]]), ["a", "b"], n_boot=10)
    with pytest.raises(ValueError, match="names"):
        mcs(np.zeros((5, 3)), ["a", "b"], n_boot=10)
    with pytest.raises(ValueError, match="2-D"):
        mcs(np.zeros(5), ["a"], n_boot=10)


def test_power_check_reads_both_directions_and_unknown() -> None:
    names = ["a", "b", "c", "sentinel"]
    res = mcs(_matrix([0.00, 0.005, 0.01, 0.20]), names, blocks=_BLOCKS, n_boot=400)
    assert "sentinel" not in res.included
    ejected = power_check(res, ["sentinel"])
    assert ejected["has_power"] is True
    assert ejected["sentinels_ejected"] == ["sentinel"]
    # a sentinel the sample cannot separate (here: indistinguishable by construction) survives
    blind = mcs(np.repeat(_matrix([0.0]), 4, axis=1), names, blocks=_BLOCKS, n_boot=100)
    survived = power_check(blind, ["sentinel"])
    assert survived["has_power"] is False
    assert "no resolving power" in survived["note"]
    none = power_check(res, ["not_a_column"])
    assert none["available"] is False
    assert none["has_power"] is None


@pytest.mark.parametrize(
    ("raw", "t", "want"),
    [
        (2.262096173148108, 120, 3),
        (np.float64(2.03), 120, 3),
        (np.float32(1.0), 120, 1),
        (np.int64(4), 120, 4),
        (3, 120, 3),
        (0.4, 120, 1),
        (-2.0, 120, 1),
        (500.5, 63, 63),
    ],
)
def test_arch_block_size_is_ceil_clamped(raw: float, t: int, want: int) -> None:
    got = arch_block_size(raw, t)
    assert got == want
    assert type(got) is int


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_block_length_raises(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        arch_block_size(bad, 120)


def test_arch_accepts_the_size_and_rejects_the_float() -> None:
    models = np.random.default_rng(1).normal(0, 1, (40, 2))
    with pytest.raises(TypeError, match="block_size"):
        SPA(np.zeros(40), models, block_size=2.26, reps=10, seed=1)  # type: ignore[arg-type]
    SPA(np.zeros(40), models, block_size=arch_block_size(2.26, 40), reps=10, seed=1).compute()
