"""Rank correlation and its significance: is a score's association with an outcome distinguishable from luck?

- `spearman` and `weighted_spearman`: the rank correlation (Pearson on average ranks), optionally
  with per-observation weights.
- `corr_tstat`, `two_sided_p`: its t statistic on an EFFECTIVE count and the Student-t p-value.
- `corr_min_n`: the minimum track-record length in correlation units (the effective count at which a
  correlation of this size first clears |t| = z).
- `expected_max_corr`: the null's expected MAXIMUM |correlation| over N trials (the False Strategy
  Theorem bar a correlation chosen from a search must clear).
- `fisher_z_test`: is the difference of two independent correlations real?

`scipy.stats.spearmanr` was checked: it takes no weights and returns NaN, not None, for a constant
series. Ranks are `scipy.stats.rankdata` (ties averaged); the weighted Pearson on them is written
out, and with unit weights it is the plain Pearson bit for bit.

Every count passed in is the EFFECTIVE one (`dependence`, `sample_weighting`): the raw count of
overlapping observations inflates every t statistic here by about sqrt(n / n_eff).

Invariants:
    - Importing this module loads the standard library only; scipy is imported when called.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from honesty_stats.multitest import expected_max_z

if TYPE_CHECKING:
    from collections.abc import Sequence

#: |r| is capped here in `corr_tstat` and `corr_min_n`: a near-perfect correlation on few distinct
#: values must not manufacture an enormous t.
R_CAP = 0.999


def _avg_ranks(xs: Sequence[float]) -> list[float]:
    from scipy.stats import rankdata

    ranks: list[float] = rankdata(xs).tolist()
    return ranks


def _weighted_pearson(xs: Sequence[float], ys: Sequence[float], w: Sequence[float]) -> float | None:
    sw = sum(w)
    if sw <= 0:
        return None
    mx = sum(wi * x for wi, x in zip(w, xs, strict=True)) / sw
    my = sum(wi * y for wi, y in zip(w, ys, strict=True)) / sw
    sxy = sum(wi * (x - mx) * (y - my) for wi, x, y in zip(w, xs, ys, strict=True))
    sxx = sum(wi * (x - mx) ** 2 for wi, x in zip(w, xs, strict=True))
    syy = sum(wi * (y - my) ** 2 for wi, y in zip(w, ys, strict=True))
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Return the Spearman rank correlation of `xs` and `ys`.

    Args:
        xs: The first series.
        ys: The second series, aligned.

    Returns:
        The correlation; None for fewer than 2 points, mismatched lengths, a NaN, or a constant
        series.
    """
    if len(xs) != len(ys) or len(xs) < 2 or any(map(math.isnan, [*xs, *ys])):
        return None
    return _weighted_pearson(_avg_ranks(xs), _avg_ranks(ys), [1.0] * len(xs))


def weighted_spearman(xs: Sequence[float], ys: Sequence[float], weights: Sequence[float]) -> float | None:
    """Return the weighted Pearson correlation of the (unweighted) average ranks.

    With sample-uniqueness weights (`sample_weighting`), a dense group cannot dominate the POINT
    estimate; the effective count corrects the standard error, this corrects the estimate.

    Args:
        xs: The first series.
        ys: The second series, aligned.
        weights: One non-negative weight per observation.

    Returns:
        The correlation; None for fewer than 2 points, mismatched lengths, a NaN, a constant series
        or weights summing to zero or less.
    """
    if len(xs) != len(ys) or len(xs) != len(weights) or len(xs) < 2 or any(map(math.isnan, [*xs, *ys])):
        return None
    return _weighted_pearson(_avg_ranks(xs), _avg_ranks(ys), weights)


def corr_tstat(r: float | None, n: float) -> float | None:
    """Return the signed t statistic `r sqrt((n - 2) / (1 - r^2))` of a correlation on `n` observations.

    Args:
        r: The correlation, or None.
        n: The EFFECTIVE observation count.

    Returns:
        The t statistic with |r| capped at `R_CAP`; None when `r` is None, `n < 3`, or either is
        non-finite.
    """
    if r is None or not (math.isfinite(r) and math.isfinite(n)) or n < 3:
        return None
    a = min(abs(r), R_CAP)
    sign = 1.0 if r >= 0 else -1.0
    return sign * a * math.sqrt((n - 2) / (1.0 - a * a))


def corr_min_n(r: float | None, z: float = 2.0) -> float | None:
    """Return the effective count at which a correlation of this size first clears |t| = z.

    Inverting `corr_tstat` at t = z gives `n >= 2 + z^2 (1 - r^2) / r^2`: the minimum track-record
    length (Bailey and Lopez de Prado) in correlation units. A small correlation needs many
    independent observations to be told from luck; this says how many.

    Args:
        r: The correlation, or None.
        z: The |t| bar.

    Returns:
        The count (|r| capped at `R_CAP`); None when `r` is None or about 0 (no finite record
        confirms noise).
    """
    if r is None:
        return None
    a = min(abs(r), R_CAP)
    if a < 1e-6:
        return None
    return 2.0 + z * z * (1.0 - a * a) / (a * a)


def two_sided_p(t: float | None, df: float | None) -> float | None:
    """Return the two-sided Student-t p-value of `t` on `df` degrees of freedom.

    Near the small effective counts where a gate decides, the t tails are materially fatter than the
    normal's.

    Args:
        t: The statistic, or None.
        df: The degrees of freedom (for a correlation, the effective count minus 2), or None.

    Returns:
        The p-value; None when either input is None or non-finite, or `df <= 0`.
    """
    if t is None or df is None or not (math.isfinite(t) and math.isfinite(df)) or df <= 0:
        return None
    from scipy import stats

    return float(2.0 * stats.t.sf(abs(t), df))


def expected_max_corr(n_trials: float, n_eff: float) -> float | None:
    """Return the null's expected maximum |correlation| across `n_trials` independent trials.

    The bar a correlation selected from a search must clear (the False Strategy Theorem; Bailey and
    Lopez de Prado, "The Deflated Sharpe Ratio"): the rank correlation's null standard error
    `1 / sqrt(n_eff - 1)` times `multitest.expected_max_z(n_trials)`. False-discovery control covers
    one run's family; this deflates for every trial ever run.

    Args:
        n_trials: The number of independent trials (`trials.effective_trials` for correlated ones).
        n_eff: The effective observation count of each trial.

    Returns:
        The bar; 0.0 for one trial (no selection); None when `n_trials < 1`, `n_eff < 3`, or
        either is non-finite.
    """
    if not (math.isfinite(n_trials) and math.isfinite(n_eff)) or n_trials < 1 or n_eff < 3:
        return None
    return (1.0 / math.sqrt(n_eff - 1.0)) * expected_max_z(n_trials)


def fisher_z_test(
    r_a: float | None, n_a: float | None, r_b: float | None, n_b: float | None
) -> tuple[float, float] | None:
    """Return Fisher's r-to-z test of the difference of two INDEPENDENT correlations.

    `z = (atanh(r_a) - atanh(r_b)) / sqrt(1 / (n_a - 3) + 1 / (n_b - 3))`. Feed the EFFECTIVE counts:
    raw counts of overlapping rows inflate z by about sqrt(n / n_eff) and fire on the overlap.

    Args:
        r_a: The first correlation, or None.
        n_a: Its effective count, or None.
        r_b: The second correlation, or None.
        n_b: Its effective count, or None.

    Returns:
        `(z, two-sided normal p)`; None when an input is None or non-finite, a count is 3 or less,
        or |r| >= 1.
    """
    if r_a is None or r_b is None or n_a is None or n_b is None:
        return None
    if not all(math.isfinite(v) for v in (r_a, n_a, r_b, n_b)):
        return None
    if n_a <= 3.0 or n_b <= 3.0 or abs(r_a) >= 1.0 or abs(r_b) >= 1.0:
        return None
    from scipy import stats

    z = (math.atanh(r_a) - math.atanh(r_b)) / math.sqrt(1.0 / (n_a - 3.0) + 1.0 / (n_b - 3.0))
    return z, float(2.0 * stats.norm.sf(abs(z)))


__all__ = [
    "R_CAP",
    "corr_min_n",
    "corr_tstat",
    "expected_max_corr",
    "fisher_z_test",
    "spearman",
    "two_sided_p",
    "weighted_spearman",
]
