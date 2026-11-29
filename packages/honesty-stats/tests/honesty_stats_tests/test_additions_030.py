"""The 0.3.0 additions to existing modules: `rank.walk_forward_ic`, the Harvey-Liu trial count,
`sharpe.psr_persistence` / `min_trl_count` and `basic.drawdown`."""

from __future__ import annotations

import math
import random

import numpy as np
import pytest

from honesty_stats import basic, rank, sharpe, trials


def _history(n_sessions: int, per: int, ic: float, seed: int = 3) -> tuple[list[tuple[float, float]], list[str]]:
    rng = random.Random(seed)
    pairs, keys = [], []
    for s in range(n_sessions):
        for _ in range(per):
            x = rng.gauss(0.0, 1.0)
            pairs.append((x, ic * x + rng.gauss(0.0, 1.0)))
            keys.append(f"d{s:02d}")
    return pairs, keys


def test_walk_forward_folds_are_contiguous_and_purged() -> None:
    pairs, keys = _history(10, 12, 0.5)
    got = rank.walk_forward_ic(pairs, keys, n_folds=2, embargo=1)
    first = [p for p, k in zip(pairs, keys, strict=True) if k < "d05"]
    second = [p for p, k in zip(pairs, keys, strict=True) if k > "d05"]  # d05 is purged
    want = [rank.spearman([x for x, _ in f], [y for _, y in f]) for f in (first, second)]
    assert not got.insufficient and got.reason is None and got.n_sessions == 10
    assert got.fold_ics == tuple(want)
    assert got.holdout_ic == want[1]
    assert got.mean_ic == pytest.approx(sum(want) / 2)  # type: ignore[arg-type]
    assert got.std_ic == pytest.approx(float(np.std([w for w in want if w is not None], ddof=1)))
    assert got.icir == pytest.approx(got.mean_ic / got.std_ic)  # type: ignore[operator]
    assert got.sign_consistency == 1.0


def test_walk_forward_is_insufficient_rather_than_a_number() -> None:
    assert rank.walk_forward_ic([(1.0, 1.0)], []).reason == "pairs/keys length mismatch"
    short = rank.walk_forward_ic(*_history(7, 12, 0.5))
    assert (short.insufficient, short.n_sessions, short.fold_ics, short.icir) == (True, 7, (), None)
    thin = rank.walk_forward_ic(*_history(8, 3, 0.5))  # 6 pairs a fold: none posts
    assert thin.insufficient and thin.fold_ics == (None, None, None, None)
    flat = rank.walk_forward_ic([(float(i % 2), float(i)) for i in range(80)], [f"d{i // 10}" for i in range(80)])
    assert flat.insufficient and flat.reason == "<2 folds posted a usable IC"


def test_walk_forward_keyless_pairs_and_a_zero_spread() -> None:
    block = [(float(i), float(i)) for i in range(12)]
    pairs = block * 4
    keys: list[str | None] = [k for k in ("a", "b", "c", "d") for _ in range(12)]
    pairs += [(0.0, 99.0)] * 5
    keys += [None] * 5
    got = rank.walk_forward_ic(pairs, keys, n_folds=2, embargo=0)
    assert got.fold_ics == (1.0, 1.0) and got.std_ic == 0.0 and got.icir is None
    mixed = rank.walk_forward_ic(*_history(12, 12, 0.0, seed=8), n_folds=3, embargo=0)
    assert mixed.sign_consistency is not None and 0.0 <= mixed.sign_consistency <= 1.0


@pytest.mark.parametrize("kwargs", [{"n_folds": 1}, {"embargo": -1}])
def test_walk_forward_refuses_bad_parameters(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="walk_forward_ic"):
        rank.walk_forward_ic([], [], **kwargs)


def test_mean_pairwise_rho_is_the_mean_overlap_correlation() -> None:
    a = [("s1", 1.0), ("s2", 0.0), ("s3", 1.0), ("s4", 0.0)]
    b = [("s1", 1.0), ("s2", 0.0), ("s3", 0.0), ("s9", 1.0)]
    c = [("s1", 0.0), ("s2", 1.0), ("s3", 1.0), ("s4", 1.0)]
    want = [np.corrcoef([1, 0, 1], [1, 0, 0])[0, 1], np.corrcoef([1, 0, 1, 0], [0, 1, 1, 1])[0, 1],
            np.corrcoef([1, 0, 0], [0, 1, 1])[0, 1]]  # fmt: skip
    assert trials.mean_pairwise_rho({"a": a, "b": b, "c": c}) == pytest.approx(sum(want) / 3)


def test_mean_pairwise_rho_skips_what_it_cannot_correlate() -> None:
    short = {"a": [("s1", 1.0), ("s2", 0.0)], "b": [("s1", 1.0), ("s2", 1.0)]}
    flat = {"a": [("s1", 1.0), ("s2", 1.0), ("s3", 1.0)], "b": [("s1", 1.0), ("s2", 0.0), ("s3", 1.0)]}
    bad = {"a": [("s1", math.nan), ("s2", 1.0), ("s3", 0.0)], "b": [("s1", 1.0), ("s2", 0.0), ("s3", 1.0)]}
    for vectors in (short, flat, bad, {}, {"only": [("s1", 1.0)]}):
        assert trials.mean_pairwise_rho(vectors) is None
    with pytest.raises(ValueError, match="min_overlap"):
        trials.mean_pairwise_rho(short, min_overlap=1)


def test_an_unmeasured_pair_never_shrinks_the_count() -> None:
    same = [(f"s{i}", float(i % 2)) for i in range(6)]
    vectors = {"a": same, "b": same, **{f"x{i}": [(f"t{i}", 1.0)] for i in range(18)}}
    rho = trials.mean_pairwise_rho(vectors)  # 1 measured pair of 190, identical: rho 1 alone
    assert rho == pytest.approx(1.0 / 190)
    assert trials.effective_trials_from_rho(20, rho) == pytest.approx(20 ** (1 - 1.0 / 190))


def test_effective_trials_from_rho() -> None:
    assert trials.effective_trials_from_rho(5, 0.51) == pytest.approx(5**0.49)
    assert trials.effective_trials_from_rho(5, None) == 5.0
    assert trials.effective_trials_from_rho(5, math.nan) == 5.0  # unknown never shrinks the count
    assert trials.effective_trials_from_rho(5, 2.0) == 1.0
    assert trials.effective_trials_from_rho(0, 0.0) == 1.0
    with pytest.raises(TypeError):
        trials.effective_trials_from_rho(4.6, 0.2)  # type: ignore[arg-type]


def test_psr_persistence_counts_the_trailing_run() -> None:
    rs = [1.0, 2.0, 1.5, -3.0, -2.0, -4.0]
    current, run = sharpe.psr_persistence(rs, 0.5)
    want = [sharpe.psr(sr, float(i)) for i in range(3, 7) if (sr := sharpe.sharpe(rs[:i])) is not None]
    trailing = 0
    for p in want:
        trailing = trailing + 1 if p is not None and p < 0.5 else 0
    assert current == want[-1]
    assert run == trailing and run >= 1
    assert sharpe.psr_persistence([1.0, 1.0, 1.0, 1.0]) == (None, 0)  # a flat prefix has no PSR
    assert sharpe.psr_persistence([0.1, 0.2]) == (None, None)
    assert sharpe.psr_persistence([0.1, 0.2, math.inf]) == (None, None)
    with pytest.raises(ValueError, match="min_n"):
        sharpe.psr_persistence(rs, min_n=1)
    with pytest.raises(ValueError, match="threshold"):
        sharpe.psr_persistence(rs, math.nan)


def test_min_trl_count() -> None:
    trl = sharpe.min_trl_psr(0.2)
    assert trl is not None and sharpe.min_trl_count(0.2, floor=30) == max(30, math.ceil(trl))
    assert sharpe.min_trl_count(0.05, floor=30) == math.ceil(sharpe.min_trl_psr(0.05) or 0)
    assert sharpe.min_trl_count(-0.1, floor=30) is None  # no length ever clears the bar
    assert sharpe.min_trl_count(math.nan, floor=30) is None
    assert sharpe.min_trl_count(0.2, floor=30, alpha=0.0) is None
    assert sharpe.min_trl_count(2.0, floor=30, g3=2.5) is None  # the standard error is undefined


def test_drawdown_of_the_cumulative_path() -> None:
    got = basic.drawdown([1.0, -2.0, 0.5, 2.0, -0.5])
    assert got == basic.Drawdown(max_dd=2.0, current_dd=0.5, tuw_frac=0.6)
    assert basic.drawdown([-1.0]) == basic.Drawdown(1.0, 1.0, 1.0)
    assert basic.drawdown([]) is None
    assert basic.drawdown([1.0, math.nan]) is None
