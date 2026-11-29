"""The effective number of INDEPENDENT trials behind a selection, from their correlation.

A deflation that charges the winner for being the best of N trials over-deflates when the trials are
near-duplicates (uniform rescalings of one rule, a grid over one knob): the bar is then set for a
wider search than took place. This estimates the independent trial count from the correlation
structure of the trials' outcome series, so a deflation (`sharpe.deflated_sharpe`'s `n_trials`,
`multitest.expected_max_z`) charges the real search width.

Lopez de Prado's ONC clusters the correlation matrix and counts clusters; the eigenvalue form here
(Galwey 2009, the standard effective number of tests) has the same intent with no clustering step:

    M_eff = (sum_i sqrt(lambda_i))^2 / sum_i lambda_i

over the non-negative eigenvalues of the M x M correlation matrix, clamped to [1, M]. Identical
trials collapse toward 1, mutually uncorrelated ones toward M. No library on numpy/scipy has it; the
correlation is `numpy.corrcoef` and the spectrum `numpy.linalg.eigvalsh`.

When the trials' outcomes are observed on DIFFERENT, partly overlapping samples, no full
correlation matrix exists. `mean_pairwise_rho` then averages the pairwise correlations on each
pair's overlap, and `effective_trials_from_rho` applies the power form `N^(1 - rho_bar)` (Harvey
and Liu, "Backtesting", 2015): `rho_bar` 0 keeps all N, 1 collapses them to one.

Invariants:
    - Importing this module loads numpy and the standard library.
    - An unmeasured correlation never shrinks the count: a pair `mean_pairwise_rho` cannot
      correlate counts as 0, and no measurable pair at all gives None, charged as N trials.
"""

from __future__ import annotations

import math
import operator
from statistics import StatisticsError, correlation
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence


def effective_trials(cols: Sequence[Sequence[float]]) -> float:
    """Return the effective independent trial count in [1, M] (Galwey's eigenvalue form).

    A constant series has no correlation with anything: its off-diagonal entries are 0, not NaN.

    Args:
        cols: M trials' outcome series, each of the same length T.

    Returns:
        The effective count; M itself (at least 1) when M < 2 or T < 3 (nothing to deduplicate).
    """
    m = len(cols)
    t = len(cols[0]) if cols else 0
    if m < 2 or t < 3:
        return float(max(1, m))
    x = np.asarray(cols, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.corrcoef(x)
    corr = np.clip(np.nan_to_num(corr, nan=0.0), -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)
    ev = np.clip(np.linalg.eigvalsh(corr), 0.0, None)
    s1 = float(np.sqrt(ev).sum())
    s2 = float(ev.sum())
    return max(1.0, min(float(m), s1 * s1 / s2))


def mean_pairwise_rho(vectors: Mapping[str, Sequence[tuple[Hashable, float]]], *, min_overlap: int = 3) -> float | None:
    """Return the mean pairwise Pearson correlation of keyed outcome vectors, on each pair's overlap.

    Each vector is `(key, outcome)` pairs (a session and its hit, say); a pair of vectors is
    correlated on the keys both observed. A pair that cannot be correlated (fewer than
    `min_overlap` shared keys, a constant side, or a non-finite outcome on the overlap) is counted
    as 0, uncorrelated: the mean then never claims more redundancy than was measured, so an
    unmeasured pair can only keep `effective_trials_from_rho`'s count up, never shrink it.

    Args:
        vectors: Trial name to its `(key, outcome)` pairs; a bool outcome reads as 0/1.
        min_overlap: The fewest shared keys a pair needs to be correlated, at least 2.

    Returns:
        The mean over every pair, or None when no pair could be correlated (or there are fewer than
        two vectors): pass that None to `effective_trials_from_rho`, which then charges the full count.

    Raises:
        ValueError: `min_overlap < 2`.
    """
    if min_overlap < 2:
        raise ValueError(f"mean_pairwise_rho: min_overlap must be >= 2, got {min_overlap}")
    names = sorted(vectors)
    rhos: list[float] = []
    measured = 0
    for i, a in enumerate(names):
        seen = dict(vectors[a])
        for b in names[i + 1 :]:
            rho = 0.0
            overlap = [(float(seen[k]), float(v)) for k, v in vectors[b] if k in seen]
            if len(overlap) >= min_overlap and all(math.isfinite(x) and math.isfinite(y) for x, y in overlap):
                xs, ys = zip(*overlap, strict=True)
                try:
                    rho = float(correlation(xs, ys))
                    measured += 1
                except StatisticsError:  # a constant side correlates with nothing
                    rho = 0.0
            rhos.append(rho)
    return sum(rhos) / len(rhos) if measured else None


def effective_trials_from_rho(n_trials: int, rho_bar: float | None) -> float:
    """Return Harvey and Liu's effective trial count `N^(1 - rho_bar)`, at least 1.

    Args:
        n_trials: The trials run, an integer (a fractional count raises rather than floors).
        rho_bar: Their mean pairwise correlation, clamped to [0, 1]; None or non-finite means it
            could not be measured, and the count is then `N` itself (the conservative direction).

    Returns:
        The effective count in `[1, max(1, N)]`.

    Raises:
        TypeError: `n_trials` is not an integer.
    """
    n = max(1, operator.index(n_trials))
    if rho_bar is None or not math.isfinite(rho_bar):
        return float(n)
    r = min(max(rho_bar, 0.0), 1.0)
    return max(1.0, float(float(n) ** (1.0 - r)))


__all__ = ["effective_trials", "effective_trials_from_rho", "mean_pairwise_rho"]
