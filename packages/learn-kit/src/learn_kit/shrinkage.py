"""Empirical-Bayes shrinkage of binomial rates and normal means, unit -> group -> stratum.

Each row is one unit's sufficient statistics in one stratum: `n` trials, `k` successes, and the
sum `s1` and sum of squares `s2` of an outcome measured on the same trials. Within a stratum each
unit's rate is shrunk toward its group's, and the group's toward the stratum's, with ONE prior
strength per stratum read off the spread of the unit rates (more real dispersion, weaker pull); a
unit with no group shrinks straight to the stratum. The mean outcome is shrunk the same way with a
normal-normal pseudo-count.

- `beta_binomial_strength`: the Beta prior's strength `a + b` by the method of moments.
- `normal_pseudo_count`: `sigma^2 / tau^2`, the within-unit over the between-unit variance.
- `HierarchicalShrinkage`: the three-level fit, with the estimator parameter protocol
  (`get_params` / `set_params`, so `sklearn.base.clone` accepts it), fitted state ending in `_`.

Checked before writing: scikit-learn's `covariance` module (Ledoit-Wolf, OAS, `ShrunkCovariance`)
shrinks covariance matrices, not rates or means; statsmodels and scipy fit no hierarchical
beta-binomial by moments (scipy's `betabinom` has no fit); PyMC and Bambi fit the full posterior
by sampling, far heavier than two moment estimates. So the estimator is written here, in the
standard library.

Invariants:
    - Pure and deterministic; the standard library only.
    - Unknown is None, never 0: a rate or mean with no trials behind it, a stratum with no
      trials, and an outcome sum that is None or not finite. A row with an unknown outcome sum
      still counts toward the rates; it is left out of every mean (its trials do not dilute one).
    - With no measurable dispersion the strength is the ceiling: the pull is the strongest allowed.
"""

from __future__ import annotations

import math
from collections.abc import Hashable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from learn_kit.forecast._estimator import Params

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Below this the between-unit variance of the means is no variance.
_TINY = 1e-12


@dataclass(frozen=True)
class Cell:
    """One unit's sufficient statistics in one stratum.

    Attributes:
        stratum: The pooling stratum (each has its own prior strength).
        group: The unit's group within the stratum, or None to shrink straight to the stratum.
        n: Trials.
        k: Successes, in `[0, n]`.
        s1: The sum of the outcome over the trials, or None when not measured.
        s2: The sum of the squared outcome, or None when not measured.
    """

    stratum: Hashable
    group: Hashable | None
    n: int
    k: int
    s1: float | None = None
    s2: float | None = None


@dataclass(frozen=True)
class Pool:
    """The pooled statistics of a stratum or a group, and its (shrunk) rate and mean.

    Attributes:
        n: Trials.
        k: Successes.
        rate: The rate (a group's shrunk toward its stratum's), or None with no trials.
        mean: The mean outcome (a group's shrunk), or None with no measured trials.
    """

    n: int
    k: int
    rate: float | None
    mean: float | None


@dataclass(frozen=True)
class Prior:
    """A stratum's pooled statistics and the two prior strengths read from its units.

    Attributes:
        pool: The stratum's pooled trials, successes, rate and mean (none shrunk).
        strength: The Beta prior strength the rates shrink with.
        pseudo: The normal-normal pseudo-count the means shrink with.
    """

    pool: Pool
    strength: float
    pseudo: float


def _var(xs: Sequence[float]) -> float:
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


def beta_binomial_strength(n: Sequence[int], k: Sequence[int], *, lo: float, hi: float) -> float:
    """Return the Beta prior strength `a + b` of a set of binomial rates, by the method of moments.

    With pooled rate `p`, the between-unit variance is the observed variance of the rates less the
    mean binomial noise, `tau^2 = var(k / n) - mean(p (1 - p) / n)`, and the strength is
    `p (1 - p) / tau^2 - 1`, clipped to `[lo, hi]`.

    Args:
        n: Trials per unit (each > 0).
        k: Successes per unit, aligned with `n`.
        lo: The floor of the strength.
        hi: The ceiling, returned when no dispersion can be measured: fewer than 3 units, no
            trials, a pooled rate of 0 or 1, or no variance beyond the noise.

    Returns:
        The strength in `[lo, hi]`.

    Raises:
        ValueError: A unit has no trials (its rate is undefined).
    """
    if any(ni <= 0 for ni in n):
        raise ValueError("every unit needs trials > 0")
    total = sum(n)
    if len(n) < 3 or total == 0:
        return hi
    p = sum(k) / total
    tau2 = _var([ki / ni for ni, ki in zip(n, k, strict=True)]) - sum(p * (1 - p) / ni for ni in n) / len(n)
    if not math.isfinite(tau2) or tau2 <= 0 or p <= 0 or p >= 1:
        return hi
    return min(max(p * (1 - p) / tau2 - 1, lo), hi)


def normal_pseudo_count(n: Sequence[int], s1: Sequence[float], s2: Sequence[float], *, min_n: int, hi: float) -> float:
    """Return the normal-normal pseudo-count `sigma^2 / tau^2` of a set of unit means.

    `sigma^2` is the pooled within-unit variance (every unit's sum of squared deviations over the
    total degrees of freedom); `tau^2` is the variance of the means of the units with at least
    `min_n` trials less their mean sampling noise `sigma^2 / n`.

    Args:
        n: Trials per unit (each > 0).
        s1: The outcome sum per unit, aligned.
        s2: The squared-outcome sum per unit, aligned.
        min_n: The units whose means enter `tau^2`.
        hi: The ceiling, returned with no degrees of freedom, fewer than 3 such units, or no
            between-unit variance.

    Returns:
        The pseudo-count in `[0, hi]` (0 when every unit's outcome is constant: no within-unit noise).

    Raises:
        ValueError: A unit has no trials (its mean is undefined).
    """
    if any(ni <= 0 for ni in n):
        raise ValueError("every unit needs trials > 0")
    dof = sum(max(ni - 1, 0) for ni in n)
    if dof <= 0:
        return hi
    sigma2 = sum(max(b - a * a / ni, 0.0) for ni, a, b in zip(n, s1, s2, strict=True)) / dof
    big = [(ni, a / ni) for ni, a in zip(n, s1, strict=True) if ni >= min_n]
    if len(big) < 3:
        return hi
    tau2 = _var([m for _n, m in big]) - sum(sigma2 / ni for ni, _m in big) / len(big)
    return min(hi, sigma2 / tau2) if tau2 > _TINY else hi


def _toward(raw: float, toward: float, weight_n: int, strength: float) -> float | None:
    # the posterior mean under a Beta or normal prior: the parent, moved toward the unit by n / (n + strength);
    # an overflow (sums near the float ceiling) is unknown, never a NaN or an infinity
    got = toward + weight_n / (weight_n + strength) * (raw - toward)
    return got if math.isfinite(got) else None


def _measured(rows: Sequence[Cell]) -> list[tuple[int, float, float]]:
    """`(n, s1, s2)` of the rows whose outcome was measured on at least one trial."""
    out = []
    for c in rows:
        if c.n > 0 and c.s1 is not None and c.s2 is not None and math.isfinite(c.s1) and math.isfinite(c.s2):
            out.append((c.n, float(c.s1), float(c.s2)))
    return out


def _rate(k: int, n: int, toward: float | None, strength: float) -> float | None:
    # no trials: the posterior is the prior (the parent); an unknown parent stays unknown
    if toward is None:
        return None
    return toward if n == 0 else _toward(k / n, toward, n, strength)


def _mean(m: list[tuple[int, float, float]], toward: float | None, pseudo: float) -> float | None:
    # an outcome never measured has no mean to shrink: None, never the parent's number
    n = sum(r[0] for r in m)
    if toward is None or n == 0:
        return None
    return _toward(sum(r[1] for r in m) / n, toward, n, pseudo)


class HierarchicalShrinkage(Params):
    """Shrinks each unit's rate and mean toward its group's, and each group's toward its stratum's.

    Args:
        min_n: The trials a unit needs to enter the dispersion estimates.
        strength_min: The floor of a stratum's Beta prior strength.
        strength_max: The ceiling of either strength (the pull with no measurable dispersion).

    Attributes:
        strata_: `stratum -> Prior`. Set by `fit`.
        groups_: `(stratum, group) -> Pool`, the shrunk group rates and means. Set by `fit`.
        rate_: The shrunk rate per input row, or None. Set by `fit`.
        mean_: The shrunk mean per input row, or None. Set by `fit`.
    """

    strata_: dict[Hashable, Prior]
    groups_: dict[tuple[Hashable, Hashable], Pool]
    rate_: tuple[float | None, ...]
    mean_: tuple[float | None, ...]

    def __init__(self, min_n: int = 20, strength_min: float = 2.0, strength_max: float = 500.0) -> None:
        self.min_n = min_n
        self.strength_min = strength_min
        self.strength_max = strength_max

    def _prior(self, rows: Sequence[Cell]) -> Prior:
        n, k = sum(c.n for c in rows), sum(c.k for c in rows)
        m = _measured(rows)
        m_n = sum(r[0] for r in m)
        big = [c for c in rows if c.n >= self.min_n and c.n > 0]
        strength = beta_binomial_strength(
            [c.n for c in big], [c.k for c in big], lo=self.strength_min, hi=self.strength_max
        )
        pseudo = normal_pseudo_count(
            [r[0] for r in m], [r[1] for r in m], [r[2] for r in m], min_n=self.min_n, hi=self.strength_max
        )
        mean = sum(r[1] for r in m) / m_n if m_n else None
        mean = mean if mean is not None and math.isfinite(mean) else None
        return Prior(Pool(n, k, k / n if n else None, mean), strength, pseudo)

    def fit(self, X: Sequence[Cell], y: None = None) -> Self:
        """Fit the priors and the shrunk rates and means.

        Args:
            X: The rows; each `(stratum, group)` pair may repeat (the units of a group).
            y: Unused (the estimator protocol).

        Returns:
            The estimator, fitted. A stratum of `X` with no trials leaves its rows' rates None.

        Raises:
            ValueError: A row has negative trials or successes outside `[0, n]`, or the strengths are
                not `0 <= strength_min <= strength_max` and finite (a negative strength would push a
                rate outside [0, 1]).
        """
        del y
        lo, hi = self.strength_min, self.strength_max
        if not (math.isfinite(lo) and math.isfinite(hi) and 0.0 <= lo <= hi):
            raise ValueError(f"need finite 0 <= strength_min <= strength_max, got {lo}, {hi}")
        rows = list(X)
        for c in rows:
            if c.n < 0 or not 0 <= c.k <= c.n:
                raise ValueError(f"a cell needs 0 <= k <= n, got n={c.n} k={c.k}")
        by_stratum: dict[Hashable, list[Cell]] = {}
        by_group: dict[tuple[Hashable, Hashable], list[Cell]] = {}
        for c in rows:
            by_stratum.setdefault(c.stratum, []).append(c)
            if c.group is not None:
                by_group.setdefault((c.stratum, c.group), []).append(c)
        self.strata_ = {s: self._prior(cells) for s, cells in by_stratum.items()}
        self.groups_ = {}
        for (st, g), cells in by_group.items():
            prior = self.strata_[st]
            n, k = sum(c.n for c in cells), sum(c.k for c in cells)
            self.groups_[(st, g)] = Pool(
                n,
                k,
                _rate(k, n, prior.pool.rate, prior.strength),
                _mean(_measured(cells), prior.pool.mean, prior.pseudo),
            )
        rates: list[float | None] = []
        means: list[float | None] = []
        for c in rows:
            prior = self.strata_[c.stratum]
            parent = self.groups_.get((c.stratum, c.group)) if c.group is not None else None
            p_rate = parent.rate if parent is not None and parent.rate is not None else prior.pool.rate
            p_mean = parent.mean if parent is not None and parent.mean is not None else prior.pool.mean
            rates.append(_rate(c.k, c.n, p_rate, prior.strength))
            means.append(_mean(_measured([c]), p_mean, prior.pseudo))
        self.rate_, self.mean_ = tuple(rates), tuple(means)
        return self


__all__ = ["Cell", "HierarchicalShrinkage", "Pool", "Prior", "beta_binomial_strength", "normal_pseudo_count"]
# measurement only: a one-package change for the proportional-CI timing (never merged)
