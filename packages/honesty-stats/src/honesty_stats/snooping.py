"""Data-snooping-robust comparison of K models graded on the SAME T rows (`[arch]` extra).

Grading K models on one sample and keeping the best biases the best model's edge upward by the search
itself. These procedures make the selection honest against that, with the stationary bootstrap
(mean block length `dependence.optimal_block_length`) applied to every model with ONE resample, so
the models' cross-correlation is kept:

- `spa_test`: Hansen (2005) Superior Predictive Ability, the consistent version of White's (2000)
  Reality Check. Is the BEST model genuinely superior to the benchmark, or is the maximum luck?
- `stepm`: Romano-Wolf stepdown with Hansen's consistent recentering (Hsu, Hsu and Kuan 2010): WHICH
  models beat the benchmark with family-wise error <= alpha.
- `model_confidence_set`: Hansen, Lunde and Nason (2011), range statistic (`mcs.mcs`): the SET of
  models indistinguishable from the best. A large set means the models are interchangeable.

The procedures are `arch.bootstrap.SPA`, `StepM` and `MCS` (Kevin Sheppard). The columns are
studentized HERE, by the stationary-bootstrap standard error of each mean differential, before arch
sees them, and arch is called with `studentize=False` so it does not studentize again (arch 9 made
`studentize=True` studentize inside every replicate). The block length is `mcs.arch_block_size`,
applied once so the studentizing resample and the test's share it.

Every input is `cols`: K series (one per model), each of length T, HIGHER IS BETTER, the benchmark at
`benchmark_idx`. Seeded and deterministic.

Invariants:
    - Importing this module loads numpy; `arch` is imported when a procedure is called.
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any, cast

import numpy as np

from honesty_stats import mcs as _mcs
from honesty_stats.dependence import optimal_block_length

if TYPE_CHECKING:
    from collections.abc import Sequence

    from numpy.typing import NDArray

# arch 9 warns on a zero-variance loss differential; spa_test's appended floor column is one BY
# DESIGN, and an all-tie model is handled before arch is called.
_CONST_DIFF_WARNING = "The loss differential has a variance of 0"


def _block_len(cols: Sequence[Sequence[float]], t: int) -> int:
    """Return the resample's block size: the optimal block length of the per-row cross-model mean."""
    n_cfg = len(cols)
    mean_row = [sum(cols[k][r] for k in range(n_cfg)) / n_cfg for r in range(t)]
    return _mcs.arch_block_size(optimal_block_length(mean_row), t)


def _studentized(
    cols: Sequence[Sequence[float]], benchmark_idx: int, block_len: int, n_boot: int, seed: int
) -> tuple[list[int], NDArray[np.float64], NDArray[np.float64]]:
    """Return the model indices, the T x M studentized differentials and their means (the t-stats)."""
    from arch.bootstrap import StationaryBootstrap

    models = [i for i in range(len(cols)) if i != benchmark_idx]
    x = np.asarray(cols, dtype=float).T
    d = x[:, models] - x[:, [benchmark_idx]]
    boot = StationaryBootstrap(block_len, d, seed=seed).apply(lambda a: a.mean(axis=0), reps=n_boot)
    se = boot.std(axis=0)
    se = np.where(se > 0, se, 1e-12)
    ds = d / se
    return models, ds, ds.mean(axis=0)


def _benchmark(cols: Sequence[Sequence[float]], benchmark_idx: int) -> int:
    # a negative index counts from the end, as a list's does, so the benchmark is never also a model
    return range(len(cols))[benchmark_idx] if cols else benchmark_idx


def _thin(cols: Sequence[Sequence[float]], benchmark_idx: int, name: str) -> dict[str, Any] | None:
    t = len(cols[0]) if cols else 0
    if len(cols) < 2 or t < 4 or not [i for i in range(len(cols)) if i != benchmark_idx]:
        return {"available": False, "note": f"{name} needs >=2 models and >=4 rows"}
    return None


def spa_test(
    cols: Sequence[Sequence[float]],
    labels: Sequence[str],
    *,
    benchmark_idx: int = 0,
    n_boot: int = 2000,
    seed: int = 0x59A0,
) -> dict[str, Any]:
    """Return Hansen's SPA (consistent) p-value for H0: no model beats the benchmark.

    Args:
        cols: K series, one per model, each of length T; higher is better.
        labels: One label per series.
        benchmark_idx: The benchmark's index in `cols` (a negative one counts from the end).
        n_boot: Bootstrap draws.
        seed: The generator seed.

    Returns:
        `available`, `spa_pvalue`, `t_stat` (Hansen's floored max statistic), `best_model`,
        `benchmark`, `block_len`, `n_boot` and a `note`; `{"available": False, "note": ...}` with
        fewer than 2 models or 4 rows.
    """
    from arch.bootstrap import SPA

    benchmark_idx = _benchmark(cols, benchmark_idx)
    if (thin := _thin(cols, benchmark_idx, "SPA")) is not None:
        return thin
    t = len(cols[0])
    block_len = _block_len(cols, t)
    models, ds, z = _studentized(cols, benchmark_idx, block_len, n_boot, seed)
    if not np.any(ds):
        # every model IS the benchmark: arch would compare 0 > 0 and report p = 0, "a real winner"
        pvalue = 1.0
    else:
        # losses: benchmark 0, model -(d / se), already studentized. The appended ZERO column is
        # Hansen's floor T = max(0, max_k t_k), which arch omits: its simulated value is 0, so it
        # floors the observed max without changing any count above a positive t.
        floor = np.zeros((t, 1))
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=_CONST_DIFF_WARNING, category=RuntimeWarning)
            spa = SPA(
                np.zeros(t),
                -np.hstack([ds, floor]),
                block_size=block_len,
                reps=n_boot,
                bootstrap="stationary",
                studentize=False,
                seed=seed,
            )
        spa.compute()
        pvalue = float(spa.pvalues["consistent"])
    best_m = int(np.argmax(z))
    return {
        "available": True,
        "spa_pvalue": round(pvalue, 4),
        "t_stat": round(max(0.0, float(z.max())), 4),
        "best_model": labels[models[best_m]],
        "benchmark": labels[benchmark_idx],
        "block_len": block_len,
        "n_boot": n_boot,
        "note": (
            "Hansen SPA (consistent): p = P(max-over-models edge vs benchmark this large under H0 of no "
            "superiority). p<0.05 => the best model genuinely beats the benchmark after snooping."
        ),
    }


def stepm(
    cols: Sequence[Sequence[float]],
    labels: Sequence[str],
    *,
    benchmark_idx: int = 0,
    alpha: float = 0.10,
    n_boot: int = 2000,
    seed: int = 0x57E9,
) -> dict[str, Any]:
    """Return the FWER-controlled SET of models that significantly beat the benchmark (StepM).

    Where SPA gives one p-value and the MCS the indistinguishable set, StepM names the models that
    beat the benchmark: one-sided superiority, studentized, stepdown with the consistent recentering
    (a model clearly WORSE than the benchmark does not inflate the critical value). An empty set means
    nothing beats the benchmark, the honest default.

    Args:
        cols: K series, one per model, each of length T; higher is better.
        labels: One label per series.
        benchmark_idx: The benchmark's index in `cols` (a negative one counts from the end).
        alpha: The family-wise error rate.
        n_boot: Bootstrap draws.
        seed: The generator seed.

    Returns:
        `available`, `alpha`, `benchmark`, `beats_benchmark` (labels, strongest first), `n_beats`,
        `block_len`, `n_boot` and a `note`; `{"available": False, "note": ...}` when too thin.
    """
    from arch.bootstrap import StepM

    benchmark_idx = _benchmark(cols, benchmark_idx)
    if (thin := _thin(cols, benchmark_idx, "StepM")) is not None:
        return thin
    t = len(cols[0])
    block_len = _block_len(cols, t)
    models, ds, z = _studentized(cols, benchmark_idx, block_len, n_boot, seed)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=_CONST_DIFF_WARNING, category=RuntimeWarning)
        sm = StepM(
            np.zeros(t),
            -ds,
            size=alpha,
            block_size=block_len,
            reps=n_boot,
            bootstrap="stationary",
            studentize=False,
            seed=seed,
        )
    sm.compute()
    beats = [models[int(cast("int", j))] for j in sm.superior_models]
    zt = {models[j]: float(z[j]) for j in range(len(models))}
    return {
        "available": True,
        "alpha": alpha,
        "benchmark": labels[benchmark_idx],
        "beats_benchmark": [labels[m] for m in sorted(beats, key=lambda m: -zt[m])],
        "n_beats": len(beats),
        "block_len": block_len,
        "n_boot": n_boot,
        "note": (
            "StepM (Romano-Wolf, consistent recentering): the models that beat the benchmark with "
            "FWER<=alpha (studentized stepdown). Empty => none clears."
        ),
    }


def model_confidence_set(
    cols: Sequence[Sequence[float]],
    labels: Sequence[str],
    *,
    alpha: float = 0.10,
    n_boot: int = 2000,
    seed: int = 0x3C50,
) -> dict[str, Any]:
    """Return the (1 - alpha) Model Confidence Set over the series (`mcs.mcs` on their negatives).

    Args:
        cols: K series, one per model, each of length T; higher is better.
        labels: One label per series.
        alpha: The set's level.
        n_boot: Bootstrap draws.
        seed: The generator seed.

    Returns:
        `available`, `mcs_labels` (in input order), `mcs_size`, `alpha`, `p_final` (the p-value of
        the test that stopped elimination), `eliminated` (label and p at elimination, in order),
        `block_len`, `n_boot` and a `note`; `{"available": False, "note": ...}` when too thin.
    """
    k = len(cols)
    t = len(cols[0]) if cols else 0
    if k < 2 or t < 4:
        return {"available": False, "note": "MCS needs >=2 models and >=4 rows"}
    block_len = _block_len(cols, t)
    res = _mcs.mcs(-np.asarray(cols, dtype=float).T, labels, alpha=alpha, n_boot=n_boot, seed=seed, block_len=block_len)
    # p_final: the smallest survivor p when more than one survives, else the last elimination's
    alive_p = [res.p_values[nm] for nm in res.included]
    p_final = min(alive_p) if len(alive_p) > 1 else max((res.p_values[nm] for nm in res.excluded), default=1.0)
    return {
        "available": True,
        "mcs_labels": [nm for nm in labels if nm in res.included],
        "mcs_size": len(res.included),
        "alpha": alpha,
        "p_final": round(p_final, 4),
        "eliminated": [{"label": nm, "p_at_elim": round(res.p_values[nm], 4)} for nm in res.excluded],
        "block_len": block_len,
        "n_boot": n_boot,
        "note": (
            "Hansen-Lunde-Nason MCS (range stat): the set of models not statistically separable from the "
            "best at 1-alpha. size 1 = decisive winner; large set = the models are interchangeable."
        ),
    }


__all__ = ["model_confidence_set", "spa_test", "stepm"]
