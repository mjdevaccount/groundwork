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

Invariants:
    - Importing this module loads numpy only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Sequence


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


__all__ = ["effective_trials"]
