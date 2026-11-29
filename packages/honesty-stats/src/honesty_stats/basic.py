"""Small-sample building blocks: a proportion interval, the Brier score, a mean interval, a Sharpe ratio.

Every function keeps one contract: an input the statistic cannot describe gives None (or a
documented error), never a number that only looks like an answer.

- `wilson`: the Wilson score interval of a proportion, through `scipy.stats.binomtest`.
- `brier`: the (weighted) mean squared error of probabilities against 0/1 outcomes.
- `mean_t_ci`: a Student-t interval on a mean, through `scipy.stats.t`.
- `drawdown`: the deepest and the current drawdown of a cumulative path, and its time under water.
- `mean_sd`, `sharpe`, `ols_slope`: plain sums in input order. `statistics.stdev`,
  `statistics.linear_regression` and numpy's pairwise sums were each checked: they move the last
  bits of the result, so a value compared against a stored one would drift, and they raise where
  these return None.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from scipy.stats import binomtest, sem, t

if TYPE_CHECKING:
    from collections.abc import Sequence


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Return the two-sided Wilson score interval for `hits` out of `n`.

    The confidence level is `erf(z / sqrt(2))`, the level the normal quantile `z` stands for, so
    the bounds equal the closed form at that `z` to float noise (1.96 is not `norm.ppf(0.975)`).

    Args:
        hits: Successes, an integral value in `[0, n]` (an integral float is accepted).
        n: Trials.
        z: The normal quantile of the interval.

    Returns:
        `(low, high)`, or None for `n <= 0`.

    Raises:
        ValueError: A non-integral or out-of-range `hits`, or a `z` so large that the level rounds
            to 1.0. `binomtest` would return NaN there, and a NaN bound compares False against any
            threshold, which is silent where it must be loud.
    """
    if n <= 0:
        return None
    if float(hits) != int(hits) or float(n) != int(n) or not 0 <= hits <= n:
        raise ValueError(f"wilson: need integral 0 <= hits <= n, got hits={hits!r} n={n!r}")
    level = math.erf(z / math.sqrt(2.0))
    if not 0.0 < level < 1.0:
        raise ValueError(f"wilson: z={z!r} gives confidence level {level!r} outside (0, 1)")
    ci = binomtest(int(hits), int(n)).proportion_ci(confidence_level=level, method="wilson")
    return (float(ci.low), float(ci.high))


def brier(scores: Sequence[float], y: Sequence[int], weights: Sequence[float] | None = None) -> float | None:
    """Return the (weighted) mean squared error of probabilities against 0/1 outcomes.

    The arithmetic is `numpy.average((y - scores) ** 2, weights=weights)`, the binary case of
    `sklearn.metrics.brier_score_loss` without the learning library. Lower is better; a single
    outcome class still scores. `forecast.score` holds the per-forecast rule and the full score.

    Args:
        scores: Probabilities in [0, 1].
        y: Outcomes, each 0 or 1, aligned with `scores`.
        weights: One weight per pair, or None for equal weights.

    Returns:
        The score, or None on empty or misaligned input or a weight sum that is not positive.

    Raises:
        ValueError: A probability outside [0, 1] (or not finite), an outcome other than 0 or 1, or
            a weight that is not finite (a NaN weight would make the score NaN, which compares
            False against any threshold).
    """
    if not scores or len(scores) != len(y) or (weights is not None and len(weights) != len(y)):
        return None
    w = None
    if weights is not None:
        w = np.asarray(weights, dtype=float)
        if not np.all(np.isfinite(w)):
            raise ValueError("brier: every weight must be finite")
        if w.sum() <= 0:
            return None
    p = np.asarray(scores, dtype=float)
    if not np.all((p >= 0.0) & (p <= 1.0)):
        raise ValueError("brier: every probability must be a finite value in [0, 1]")
    if any(v not in (0, 1) for v in y):
        raise ValueError("brier: every outcome must be 0 or 1")
    obs = np.asarray(y, dtype=float)
    return float(np.average((obs - p) ** 2, weights=w))


def mean_t_ci(xs: Sequence[float], level: float = 0.95) -> tuple[float, float, float] | None:
    """Return `(mean, low, high)`: a Student-t interval on the mean of `xs`.

    Degrees of freedom `n - 1`; the standard error comes from the `ddof=1` sample sd. A normal
    quantile (1.96) from n = 2 upward is too narrow on exactly the small samples an interval
    matters for: t is 2.78 at n = 5 and 2.26 at n = 10.

    Args:
        xs: The sample.
        level: The two-sided confidence level.

    Returns:
        The triple, `(m, m, m)` when the sample has no spread, or None for fewer than two points.
    """
    n = len(xs)
    if n < 2:
        return None
    m = float(sum(xs) / n)
    se = float(sem(list(xs), ddof=1))
    if se == 0.0:
        return (m, m, m)
    lo, hi = t.interval(level, df=n - 1, loc=m, scale=se)
    return (m, float(lo), float(hi))


def mean_sd(xs: Sequence[float]) -> tuple[float, float]:
    """Return `(mean, sample sd with ddof=1)`; the sd is 0.0 for a single point.

    Raises:
        ZeroDivisionError: An empty series; check `n == 0` first.
    """
    n = len(xs)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return m, math.sqrt(var)


def sharpe(xs: Sequence[float], *, ddof: int = 1) -> float | None:
    """Return the per-observation Sharpe ratio, `mean / sd`, not annualised.

    Args:
        xs: The per-period outcomes.
        ddof: 1 (default) for the sample sd that the PSR, DSR and CSCV maths assume; 0 for the
            population sd, for figures that must stay comparable with ones computed that way.

    Returns:
        The ratio, or None for fewer than two points or no spread. Flooring the sd at a tiny
        epsilon instead would score a flat series near 1e9.
    """
    n = len(xs)
    if n < 2 or min(xs) == max(xs):  # equal values: plain sums can leave a ~1e-36 variance
        return None
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - ddof)
    return m / math.sqrt(var) if var > 0.0 else None


def ols_slope(xs: Sequence[float], ys: Sequence[float], *, min_n: int = 2, min_sxx: float = 0.0) -> float | None:
    """Return the least-squares slope of `ys` on `xs`, `Sxy / Sxx` about the means.

    Args:
        xs: The regressor.
        ys: The response, aligned with `xs`.
        min_n: Fewer points than this and no slope is returned; at least 2.
        min_sxx: `Sxx` at or below this and no slope is returned (x has no spread to identify one).

    Returns:
        The slope, or None under either guard.

    Raises:
        ValueError: `min_n < 2`.
    """
    if min_n < 2:
        raise ValueError(f"ols_slope: min_n must be >= 2, got {min_n}")
    n = len(xs)
    if n < min_n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= min_sxx:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    return sxy / sxx


@dataclass(frozen=True)
class Drawdown:
    """The drawdowns of the cumulative path of a series of outcomes (`drawdown`).

    Attributes:
        max_dd: The deepest fall from a running peak, in the outcomes' units (0.0 or more).
        current_dd: The fall from the running peak at the last step.
        tuw_frac: The fraction of steps that ended strictly below the running peak.
    """

    max_dd: float
    current_dd: float
    tuw_frac: float


def drawdown(xs: Sequence[float]) -> Drawdown | None:
    """Return the drawdowns of the cumulative sum of `xs`, the path starting at 0 (the peak never below 0).

    Args:
        xs: The per-step outcomes (returns, R multiples), in time order.

    Returns:
        The drawdowns, or None for an empty series or a non-finite value.
    """
    if len(xs) == 0 or not all(map(math.isfinite, xs)):
        return None
    cum = peak = max_dd = 0.0
    under = 0
    for x in xs:
        cum += x
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if cum < peak:
            under += 1
    return Drawdown(max_dd, peak - cum, under / len(xs))


__all__ = ["Drawdown", "brier", "drawdown", "mean_sd", "mean_t_ci", "ols_slope", "sharpe", "wilson"]
