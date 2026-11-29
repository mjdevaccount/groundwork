"""Chance-corrected agreement of two labellers on the same binary items.

- `cohen_kappa` / `kappa_ci`: Cohen's kappa and its large-sample interval.
- `gwet_ac1`: Gwet's AC1; read it beside kappa where one answer dominates (kappa's chance
  correction degenerates there).

statsmodels (`inter_rater.cohens_kappa`) and scikit-learn (`cohen_kappa_score`) were checked:
the values match (the interval is the one statsmodels reports), and neither belongs in a
numpy/scipy core for three closed forms.

Invariants:
    - Pure, standard library only.
    - A statistic the data cannot define is None, never a number.
"""

from __future__ import annotations

from collections.abc import Sequence

#: The positive label of a binary item.
YES = "yes"
#: The two-sided 95% normal quantile, `NormalDist().inv_cdf(0.975)`.
Z95 = 1.959963984540054
#: `(labeller a, labeller b)` labels of the same items.
Pairs = Sequence[tuple[str, str]]


def _decided(pairs: Pairs) -> tuple[int, float] | None:
    """Return `(n, observed agreement)`, or None below two pairs."""
    n = len(pairs)
    if n < 2:
        return None
    return n, sum(1 for a, b in pairs if a == b) / n


def cohen_kappa(pairs: Pairs) -> float | None:
    """Return Cohen's kappa over binary `(a, b)` label pairs.

    Both labels are `"yes"` or anything else (read as no); abstentions belong outside `pairs`.

    Returns:
        Kappa, or None when it is undefined: under two pairs, or both labellers one-sided on the
        same answer (chance agreement 1.0).
    """
    got = _decided(pairs)
    if got is None:
        return None
    n, po = got
    pa = sum(1 for a, _ in pairs if a == YES) / n
    pb = sum(1 for _, b in pairs if b == YES) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if pe >= 1.0:
        return None
    return (po - pe) / (1 - pe)


def kappa_ci(pairs: Pairs, z: float = Z95) -> tuple[float, float] | None:
    """Return the confidence interval of Cohen's kappa over binary `(a, b)` label pairs.

    The interval is `kappa +- z * SE`, with SE the large-sample standard error of Fleiss, Cohen and
    Everitt (1969), the one statsmodels' `cohens_kappa` reports; each end is clipped to [-1, 1].

    Args:
        pairs: As `cohen_kappa`.
        z: The normal quantile; `Z95` (default) for a 95% interval.

    Returns:
        `(low, high)`, or None wherever `cohen_kappa` is None.
    """
    k = cohen_kappa(pairs)
    if k is None:
        return None
    n = len(pairs)
    cells = {
        (x, y): sum(1 for a, b in pairs if (a == YES) == x and (b == YES) == y) / n
        for x in (True, False)
        for y in (True, False)
    }
    row = {x: cells[(x, True)] + cells[(x, False)] for x in (True, False)}
    col = {y: cells[(True, y)] + cells[(False, y)] for y in (True, False)}
    pe = sum(row[c] * col[c] for c in (True, False))
    diag = sum(cells[(c, c)] * (1 - (row[c] + col[c]) * (1 - k)) ** 2 for c in (True, False))
    off = (1 - k) ** 2 * sum(
        cells[(x, y)] * (col[x] + row[y]) ** 2 for x in (True, False) for y in (True, False) if x != y
    )
    var = max(diag + off - (k - pe * (1 - k)) ** 2, 0.0) / (n * (1 - pe) ** 2)
    se = var**0.5
    return max(k - z * se, -1.0), min(k + z * se, 1.0)


def gwet_ac1(pairs: Pairs) -> float | None:
    """Return Gwet's AC1 over binary `(a, b)` label pairs.

    Chance agreement is `2 * pi * (1 - pi)`, with `pi` the pooled share of `"yes"`, so the statistic
    stays defined and bounded where one answer dominates.

    Returns:
        AC1, or None under two pairs.
    """
    got = _decided(pairs)
    if got is None:
        return None
    n, po = got
    pi = sum((a == YES) + (b == YES) for a, b in pairs) / (2 * n)
    pe = 2 * pi * (1 - pi)
    return (po - pe) / (1 - pe)


__all__ = ["YES", "Z95", "Pairs", "cohen_kappa", "gwet_ac1", "kappa_ci"]
