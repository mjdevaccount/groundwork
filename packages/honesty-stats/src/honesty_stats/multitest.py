"""False-discovery-rate control over a family of p-values, and the selection bar of a search.

`bh_fdr` returns which hypotheses survive: Benjamini-Yekutieli by default (valid under arbitrary
dependence between the tests), plain Benjamini-Hochberg on request. `qvalues` returns the adjusted
p-values themselves (`scipy.stats.false_discovery_control`, with an untested hypothesis kept as
None). `expected_max_z` is the scale-free expected maximum of N null z-scores, the selection bias a
statistic chosen as the best of N trials carries (`sharpe`, `rank.expected_max_corr`).

`scipy.stats.false_discovery_control` and statsmodels' `multipletests` were checked. Both return
ADJUSTED p-values, `p * m * c / rank`, and a caller compares those to alpha; on grid p-values such
as `k / (B + 1)` (a permutation or bootstrap test) that float order disagrees with the step-up's own
comparison at the threshold. This module compares `p` with `rank / (m * c) * alpha`, and a test
holds it equal to scipy away from that boundary. Neither library has a slot for an untested
hypothesis; here a None is one.

Invariants:
    - Importing this module loads the standard library only; scipy is imported when called.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def bh_fdr(pvals: Sequence[float | None], alpha: float = 0.10, *, dependent: bool = True) -> list[bool]:
    """Return which p-values survive false-discovery-rate control at `alpha`, in input order.

    The step-up compares each p to `rank / (m * c) * alpha` (never `p * m * c / rank` to `alpha`:
    the two float orders disagree at the threshold on grid p-values such as `k / (B + 1)`).

    Args:
        pvals: The family's p-values; a None is an untested hypothesis and never passes.
        alpha: The FDR level.
        dependent: True (default) for Benjamini-Yekutieli, which multiplies the threshold's
            denominator by `c(m) = sum(1/i)` and controls FDR under any dependence between the
            tests; False for plain Benjamini-Hochberg (valid under independence or PRDS).

    Returns:
        One bool per p-value. Never raises.

    Invariants:
        - The family size `m` counts tested hypotheses only: a None neither passes nor loosens
          the bar for the others.
    """
    m = len(pvals)
    if m == 0:
        return []
    n_real = sum(1 for p in pvals if p is not None)
    if n_real == 0:
        return [False] * m
    c_m = sum(1.0 / i for i in range(1, n_real + 1)) if dependent else 1.0
    order = sorted(range(m), key=lambda i: (pvals[i] is None, pvals[i] if pvals[i] is not None else 1.0))
    kmax = 0
    for rank, i in enumerate(order, start=1):
        p = pvals[i]
        if p is not None and p <= rank / (n_real * c_m) * alpha:
            kmax = rank
    passed = [False] * m
    for i in order[:kmax]:
        passed[i] = True
    return passed


def qvalues(pvals: Sequence[float | None], *, dependent: bool = True) -> list[float | None]:
    """Return the false-discovery-adjusted p-values (q-values), in input order.

    `scipy.stats.false_discovery_control` over the tested hypotheses only: a None never enters the
    family size m and stays None. To decide survival at a level, use `bh_fdr` (see the module
    docstring for why comparing these to alpha is not the same step-up at the boundary).

    Args:
        pvals: The family's p-values; a None is an untested hypothesis.
        dependent: True (default) for Benjamini-Yekutieli, False for Benjamini-Hochberg.

    Returns:
        One q-value (or None) per p-value.
    """
    idx = [i for i, p in enumerate(pvals) if p is not None]
    out: list[float | None] = [None] * len(pvals)
    if idx:
        from scipy.stats import false_discovery_control

        qs = false_discovery_control([pvals[i] for i in idx], method="by" if dependent else "bh")
        for i, q in zip(idx, qs.tolist(), strict=True):
            out[i] = q
    return out


#: The Euler-Mascheroni constant, the weight of `expected_max_z`'s second term.
EULER_MASCHERONI = 0.5772156649015329


def expected_max_z(n_trials: float) -> float:
    """Return the expected MAXIMUM of `n_trials` independent standard normals.

    `(1 - c) Phi^-1(1 - 1/N) + c Phi^-1(1 - 1/(N e))`, `c` the Euler-Mascheroni constant (the
    two-term form of the False Strategy Theorem). Scale-free: multiply by a statistic's own null
    standard error to get the bar that statistic must clear when chosen as the best of N.

    A fractional count is used as it is, never floored: `trials.effective_trials` returns one, and
    flooring it would always under-correct (an effective 1.9 trials would clear no bar at all).

    Args:
        n_trials: The number of independent trials (`trials.effective_trials` for correlated ones).

    Returns:
        The expected maximum, floored at 0.0 (the approximation goes negative just above one
        trial); 0.0 for one trial or fewer (no selection to correct); NaN for a NaN count (unknown,
        never "no correction") and infinity for an infinite one.
    """
    n = float(n_trials)
    if math.isnan(n):
        return math.nan
    if n <= 1.0:
        return 0.0
    if math.isinf(n):
        return math.inf
    from scipy import stats

    z1 = float(stats.norm.ppf(1.0 - 1.0 / n))
    z2 = float(stats.norm.ppf(1.0 - 1.0 / (n * math.e)))
    return max(0.0, (1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)


__all__ = ["EULER_MASCHERONI", "bh_fdr", "expected_max_z", "qvalues"]
