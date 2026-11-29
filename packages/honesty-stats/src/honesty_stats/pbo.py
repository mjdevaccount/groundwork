"""The probability of overfitting a selection, by combinatorially symmetric cross-validation (CSCV).

When the best of N candidate configurations is picked on one sample, how likely is the pick to
fall BELOW the median out of sample? CSCV answers it without a model (Bailey, Borwein, Lopez de
Prado and Zhu, 2014/2017):

1. A matrix `M` with T rows (time slices) and N columns (configurations); `M[t][n]` is
   configuration n's outcome in period t, in the metric the selection ranks by.
2. The rows split into S disjoint, time-contiguous blocks (S even).
3. For each of the `C(S, S/2)` in-sample / out-of-sample splits: `n*` = the in-sample best by
   Sharpe ratio; `r` = its out-of-sample rank among the N configurations (1 = worst, ties
   averaged); `omega = r / (N + 1)` (the paper's convention, which keeps the logit finite at small
   N); `lambda = ln(omega / (1 - omega))`.
4. `PBO = mean(lambda <= 0)`: the share of splits in which the in-sample best is at or below the
   out-of-sample median. A common bar is PBO < 0.2.

Diagnostics beside it: the degradation slope (OLS of the out-of-sample Sharpe of `n*` on its
in-sample Sharpe across splits; a slope at or below 0 is the overfitting signature), the
probability of loss (the share with a negative out-of-sample Sharpe), and the modal share of `n*`.

The rank is over the N CONFIGURATIONS, not the S blocks. `embargo_rows` trims the leading rows of
every block before scoring, to gap the seam between halves when the labels overlap. The published
CSCV codes were checked (`pypbo`, unmaintained; the reference R `pbo` package); none is a numpy
or scipy library, so the algorithm is here, on the standard library.
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import TYPE_CHECKING, TypedDict

from honesty_stats import basic

if TYPE_CHECKING:
    from collections.abc import Sequence


class PBOResult(TypedDict):
    """What `cscv_pbo` reports.

    Attributes:
        pbo: The probability of overfitting; None when no split resolved.
        slope: The degradation slope; None when no split resolved or the in-sample Sharpe ratios
            of `n*` have no spread.
        prob_loss: The share of splits whose `n*` lost out of sample; None when no split resolved.
        n_star_modal_share: The share of splits that selected the MODAL winner; None when no split
            resolved. Near 1 the slope is NOT a diagnostic: on complementary halves of one sample,
            `mean_OOS = 2 * mean_total - mean_IS` by identity when the same configuration wins
            every split, so the slope reads about -1 for any series, a stationary one included.
            Read the slope only when the winner varies.
        n_combos: Splits that resolved.
        n_configs: N.
        s_blocks: S as used (an odd request is floored to even).
    """

    pbo: float | None
    slope: float | None
    prob_loss: float | None
    n_star_modal_share: float | None
    n_combos: int
    n_configs: int
    s_blocks: int


def avg_rank(values: Sequence[float], target_idx: int) -> float:
    """Return the rank of `values[target_idx]` among `values`, 1 = smallest; ties take the mean rank."""
    v = values[target_idx]
    less = sum(1 for x in values if x < v)
    ties = sum(1 for x in values if x == v)
    return less + (ties + 1) / 2.0


def block_rows(t: int, s: int) -> list[list[int]]:
    """Split the row indices `0..t-1` into `s` contiguous blocks whose sizes differ by at most one."""
    base, rem = divmod(t, s)
    blocks, start = [], 0
    for b in range(s):
        size = base + (1 if b < rem else 0)
        blocks.append(list(range(start, start + size)))
        start += size
    return blocks


def _empty(n_configs: int, s_blocks: int) -> PBOResult:
    return {
        "pbo": None,
        "slope": None,
        "prob_loss": None,
        "n_star_modal_share": None,
        "n_combos": 0,
        "n_configs": n_configs,
        "s_blocks": s_blocks,
    }


def _column_sharpes(matrix: Sequence[Sequence[float]], rows: list[int], n_cfg: int) -> list[float | None]:
    return [basic.sharpe([matrix[r][n] for r in rows]) for n in range(n_cfg)]


def _oos_rank(sr_oos: list[float | None], n_star: int) -> tuple[float, int]:
    """The OOS rank of `n_star` among the configurations whose OOS Sharpe is defined, and their count."""
    defined = [(n, v) for n, v in enumerate(sr_oos) if v is not None]
    vals = [v for _, v in defined]
    return avg_rank(vals, [n for n, _ in defined].index(n_star)), len(vals)


def cscv_pbo(matrix: Sequence[Sequence[float]], s_blocks: int = 10, *, embargo_rows: int = 0) -> PBOResult:
    """Run CSCV over `matrix` (rows = T periods, columns = N configurations).

    A split is skipped when either half has fewer than two rows, when no configuration has a
    defined in-sample Sharpe ratio, or when the winner's out-of-sample Sharpe ratio is undefined;
    the out-of-sample rank is then taken over the configurations whose Sharpe ratio is defined.

    Args:
        matrix: The performance matrix; every row has N entries.
        s_blocks: S, the number of contiguous blocks; an odd value is floored to even.
        embargo_rows: Leading rows of each block left out of every score.

    Returns:
        The `PBOResult`. Its statistics are None for an empty matrix, fewer than two
        configurations, fewer rows than blocks, or no resolved split.
    """
    if not matrix or not matrix[0]:
        return _empty(0, s_blocks)
    t, n_cfg = len(matrix), len(matrix[0])
    s = s_blocks if s_blocks % 2 == 0 else s_blocks - 1
    if s < 2 or t < s or n_cfg < 2:
        return _empty(n_cfg, s)
    blocks = [blk[embargo_rows:] for blk in block_rows(t, s)] if embargo_rows > 0 else block_rows(t, s)

    lambdas: list[float] = []
    is_star: list[float] = []
    oos_star: list[float] = []
    star_counts: dict[int, int] = {}
    losses = 0
    for is_blocks in combinations(range(s), s // 2):
        held = set(is_blocks)
        is_rows = [r for b in is_blocks for r in blocks[b]]
        oos_rows = [r for b in range(s) if b not in held for r in blocks[b]]
        if len(is_rows) < 2 or len(oos_rows) < 2:
            continue
        sr_is = _column_sharpes(matrix, is_rows, n_cfg)
        cand = [(v, n) for n, v in enumerate(sr_is) if v is not None]
        if not cand:
            continue
        best_is, n_star = max(cand)
        sr_oos = _column_sharpes(matrix, oos_rows, n_cfg)
        star_oos = sr_oos[n_star]
        if star_oos is None:
            continue
        r, n_here = _oos_rank(sr_oos, n_star)
        omega = min(max(r / (n_here + 1.0), 1e-9), 1.0 - 1e-9)
        lambdas.append(math.log(omega / (1.0 - omega)))
        is_star.append(best_is)
        oos_star.append(star_oos)
        star_counts[n_star] = star_counts.get(n_star, 0) + 1
        losses += star_oos < 0.0

    n_eval = len(lambdas)
    if n_eval == 0:
        return _empty(n_cfg, s)
    return {
        "pbo": sum(1 for lam in lambdas if lam <= 0.0) / n_eval,
        "slope": basic.ols_slope(is_star, oos_star),
        "prob_loss": losses / n_eval,
        "n_star_modal_share": max(star_counts.values()) / n_eval,
        "n_combos": n_eval,
        "n_configs": n_cfg,
        "s_blocks": s,
    }


__all__ = ["PBOResult", "avg_rank", "block_rows", "cscv_pbo"]
