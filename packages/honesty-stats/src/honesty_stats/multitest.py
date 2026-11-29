"""False-discovery-rate control over a family of p-values.

`bh_fdr` returns which hypotheses survive: Benjamini-Yekutieli by default (valid under arbitrary
dependence between the tests), plain Benjamini-Hochberg on request.

`scipy.stats.false_discovery_control` and statsmodels' `multipletests` were checked. Both return
ADJUSTED p-values, `p * m * c / rank`, and a caller compares those to alpha; on grid p-values such
as `k / (B + 1)` (a permutation or bootstrap test) that float order disagrees with the step-up's own
comparison at the threshold. This module compares `p` with `rank / (m * c) * alpha`, and a test
holds it equal to scipy away from that boundary. Neither library has a slot for an untested
hypothesis; here a None is one.

Invariants:
    - Pure, standard library only.
"""

from __future__ import annotations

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


__all__ = ["bh_fdr"]
