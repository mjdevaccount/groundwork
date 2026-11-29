"""The Model Confidence Set (`[arch]` extra): which models cannot be told apart from the best?

False-discovery ranking answers "which models beat ZERO, allowing for how many were tested". It does
not answer what decides whether to adopt one: is the winner distinguishable from the alternatives,
including from doing nothing? The argmax of thirty-odd models over a few dozen blocks always has a
winner, and it is often only the luckiest draw.

Hansen, Lunde and Nason's Model Confidence Set (Econometrica 79(2), 2011) returns the SET of models
that cannot be separated from the best at confidence 1 - alpha, rather than a point winner. If a
do-nothing model is in the set, there is no evidence for any tuned one.

- **The library does the procedure.** `arch.bootstrap.MCS` (Kevin Sheppard) with the RANGE statistic
  (`method="R"`): `T_R = max_ij |dbar_ij| / se_ij`, eliminate `argmax_i max_j t_ij`, bootstrap
  p-values made monotone by a running maximum, as in the paper.
- **Bootstrap by BLOCK.** Rows inside one block (one shared regime) are not independent draws. With
  `blocks`, each column is collapsed to one SUM per block (time order = first appearance) and the
  stationary bootstrap resamples blocks, so a resampled block carries all its rows. Sums, not means:
  within a draw every model shares the denominator, so the per-row ranking is kept.
- **Paired losses.** Every model is graded on the SAME rows, so shared per-row noise cancels.
- **Identical columns are ONE model.** arch divides a zero pairwise difference by a zero bootstrap
  variance (NaN), and a NaN statistic reads as p = 0, ejecting a model for being a duplicate.
  Duplicates are collapsed before the call and share their representative's fate.

Lower loss is better: pass the negative of a gain.

Invariants:
    - Importing this module loads numpy; `arch` is imported when `mcs` is called.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from honesty_stats.dependence import optimal_block_length

if TYPE_CHECKING:
    from collections.abc import Sequence

    from numpy.typing import ArrayLike, NDArray

#: 90% is the paper's usual working level: the aim is to RULE OUT alternatives, and an over-strict
#: alpha keeps everything in the set and says nothing.
DEFAULT_ALPHA = 0.10
#: The default bootstrap draw count.
DEFAULT_BOOT = 2000
#: Fewer independent blocks than this attach an underpowered reason to the result.
MIN_BLOCKS = 20


@dataclass(frozen=True)
class McsResult:
    """The surviving set plus the full elimination order.

    Attributes:
        included: The survivors, best first by mean loss.
        excluded: The eliminated models, in elimination order (worst first).
        p_values: Model -> its monotone MCS p-value (the level at which it would just enter the set).
        mean_loss: Model -> its mean loss over the paired rows.
        alpha: The set's level.
        n_obs: Rows in the loss matrix.
        n_blocks: Independent resampling units.
        n_boot: Bootstrap draws.
        reasons: Caveats on reading the set (an underpowered sample).
    """

    included: list[str]
    excluded: list[str]
    p_values: dict[str, float]
    mean_loss: dict[str, float]
    alpha: float
    n_obs: int
    n_blocks: int
    n_boot: int
    reasons: list[str] = field(default_factory=list)


def arch_block_size(block_len: float, t: int) -> int:
    """Return the INTEGER `block_size` arch >= 9 takes, from a mean block length.

    arch's SPA, StepM and MCS take an int in [1, t] (a float, even 5.0, raises `TypeError`); arch 8
    took the float as the stationary bootstrap's mean block length exactly, so any integer rule moves
    the draws. CEIL, clamped to [1, t]: a block SHORTER than the dependence scale under-states the
    variance of the mean (p-values too small), a longer one only costs power, the conservative side
    for a data-snooping guard.

    Args:
        block_len: A mean block length (`dependence.optimal_block_length`, a float >= 1).
        t: The row count.

    Returns:
        The block size.

    Raises:
        ValueError: `block_len` is not finite (`optimal_block_length` of a series holding a
            non-finite value).
    """
    b = float(block_len)
    if not np.isfinite(b):
        raise ValueError(f"block length must be finite; got {block_len!r}")
    return int(min(max(np.ceil(b), 1), max(int(t), 1)))


def _block_sums(losses: NDArray[np.float64], blocks: NDArray[Any]) -> NDArray[np.float64]:
    """Collapse rows to one row per block, in first-appearance (time) order."""
    _, first, inverse = np.unique(blocks, return_index=True, return_inverse=True)
    sums = np.zeros((first.size, losses.shape[1]))
    np.add.at(sums, inverse.ravel(), losses)
    return sums[np.argsort(first)]  # np.unique sorts the keys; restore time order


def mcs(
    losses: NDArray[np.float64],
    names: Sequence[str],
    *,
    blocks: ArrayLike | None = None,
    alpha: float = DEFAULT_ALPHA,
    n_boot: int = DEFAULT_BOOT,
    seed: int = 12345,
    block_len: float | None = None,
) -> McsResult:
    """Return the Hansen-Lunde-Nason MCS (range statistic) via `arch.bootstrap.MCS`, stationary bootstrap.

    Args:
        losses: The (n_obs x n_models) loss matrix; LOWER IS BETTER.
        names: One name per column.
        blocks: A per-row grouping key; omit only if the rows really are independent draws.
        alpha: The set's level.
        n_boot: Bootstrap draws.
        seed: The generator seed.
        block_len: The stationary bootstrap's mean block length over the (block) rows; defaults to
            `optimal_block_length` of the cross-model mean loss.

    Returns:
        The surviving set, the elimination order and every model's p-value.

    Raises:
        ValueError: `losses` is not 2-D, `names` does not match its columns, or a loss is not finite.
    """
    from arch.bootstrap import MCS

    if losses.ndim != 2:
        raise ValueError("losses must be 2-D (n_obs x n_models)")
    n_obs, n_models = losses.shape
    if n_models != len(names):
        raise ValueError(f"names has {len(names)} entries for {n_models} columns")
    if not np.isfinite(losses).all():
        raise ValueError("losses contains NaN/inf: grade every model on every row")

    keys = np.arange(n_obs) if blocks is None else np.asarray(blocks)
    n_blocks = int(np.unique(keys).size)
    mean_loss = {names[j]: float(losses[:, j].mean()) for j in range(n_models)}
    reasons: list[str] = []
    if n_blocks < MIN_BLOCKS:
        # not fatal, but a bootstrap over a dozen blocks cannot separate near-ties: a full surviving
        # set here reads "underpowered", not "all equally good"
        reasons.append(
            f"only {n_blocks} independent blocks: MCS is underpowered; a full surviving set here means "
            "'cannot tell', not 'all equivalent'"
        )
    rows = losses if n_blocks == n_obs else _block_sums(losses, keys)
    _, rep_of, member = np.unique(rows, axis=1, return_index=True, return_inverse=True)
    reps = np.sort(rep_of)  # one representative column per distinct model
    if reps.size < 2:
        return McsResult(
            included=sorted(names, key=lambda nm: mean_loss[nm]),
            excluded=[],
            p_values=dict.fromkeys(names, 1.0),
            mean_loss=mean_loss,
            alpha=alpha,
            n_obs=n_obs,
            n_blocks=n_blocks,
            n_boot=n_boot,
            reasons=reasons,
        )

    length = block_len if block_len is not None else optimal_block_length(rows[:, reps].mean(axis=1).tolist())
    bl = arch_block_size(length, rows.shape[0])
    m = MCS(rows[:, reps], size=alpha, reps=n_boot, block_size=bl, method="r", bootstrap="stationary", seed=seed)
    m.compute()
    p_rep = {int(k): float(p) for k, p in m.pvalues["Pvalue"].items()}  # representative position -> p
    pos = {int(c): k for k, c in enumerate(reps)}
    rep_pos = [pos[int(rep_of[g])] for g in np.ravel(member)]  # column -> representative position
    p_values = {names[j]: p_rep[rep_pos[j]] for j in range(n_models)}
    # arch keeps a model at p > size; the rest are out, in arch's (worst-first) order
    excluded = [names[j] for k in p_rep if p_rep[k] <= alpha for j in range(n_models) if rep_pos[j] == k]
    included = sorted((nm for nm in names if nm not in excluded), key=lambda nm: mean_loss[nm])
    return McsResult(
        included=included,
        excluded=excluded,
        p_values=p_values,
        mean_loss=mean_loss,
        alpha=alpha,
        n_obs=n_obs,
        n_blocks=n_blocks,
        n_boot=n_boot,
        reasons=reasons,
    )


def power_check(result: McsResult, sentinel_names: Sequence[str]) -> dict[str, Any]:
    """Return whether the set managed to eject models KNOWN to be bad.

    A wide surviving set has two readings with IDENTICAL output and opposite meanings: the models
    are equivalent, or this sample cannot tell them apart. Hansen, Lunde and Nason are explicit that
    uninformative data yield a set with many models, and the range statistic's critical value grows
    with the number of candidates, so many near-duplicate models widen the set mechanically. A
    sentinel settles it: a column built to be bad. If the procedure cannot eject it, no membership
    claim from that run is informative, a comforting one included.

    Args:
        result: An `mcs` result.
        sentinel_names: The columns built to be bad.

    Returns:
        `available`, `has_power` (None when no sentinel was run: unknown, not False),
        `sentinels_survived`, `sentinels_ejected`, `sentinel_p_values` and a `note`.
    """
    present = [nm for nm in sentinel_names if nm in result.mean_loss]
    survived = [nm for nm in present if nm in result.included]
    ejected = [nm for nm in present if nm not in result.included]
    if not present:
        note = "no sentinel in this run: set width cannot be read as evidence either way"
    elif survived:
        note = (
            "the set could not eject a model built to be bad: this sample has no resolving power and NO "
            "membership claim from this run is informative"
        )
    else:
        note = (
            "known-bad models were ejected: the set separates, so membership is a statement about the "
            "models rather than about the sample"
        )
    return {
        "available": bool(present),
        "has_power": (None if not present else not survived),
        "sentinels_survived": survived,
        "sentinels_ejected": ejected,
        "sentinel_p_values": {nm: round(result.p_values.get(nm, 1.0), 4) for nm in present},
        "note": note,
    }


__all__ = ["DEFAULT_ALPHA", "DEFAULT_BOOT", "MIN_BLOCKS", "McsResult", "arch_block_size", "mcs", "power_check"]
