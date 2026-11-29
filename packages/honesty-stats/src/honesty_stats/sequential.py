"""Sequential tests: decide while the evidence arrives, at stated error rates.

- `sprt_llr`, `sprt`: Wald's sequential probability ratio test of a Bernoulli rate on win/loss
  counts (H0: `p = p0` against H1: `p = p1`), with Wald's boundaries and an optional minimum sample.
- `mde_rate`: the smallest rate a one-sided normal test at `n` trials can tell from `p0`.
- `look_reached`: the latest pre-registered look a sample has reached (group-sequential looks).
- `cusum_below`: Page's one-sided CUSUM of a shortfall below a target mean.

A streak rule ("stop after K losses in a row") is not a test: an alternative identical to the null
loses a paired comparison half the time, so the streak trips with certainty as evaluations pile up,
while a genuinely worse one can dodge it. The SPRT turns the stopping constant into two error rates.

statsmodels and scipy were checked: neither has an SPRT (statsmodels' sequential tools are
group-sequential spending functions, not Wald's test), nor a one-sided CUSUM on a known target.
Each function here is a few lines of arithmetic on the standard library.

Invariants:
    - Importing this module loads the standard library only.
    - A count is an integer: a fractional count raises TypeError, never floors.
"""

from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

#: What an SPRT concludes after the counts so far.
SprtDecision = Literal["accept_h0", "accept_h1", "continue"]


@dataclass(frozen=True)
class Sprt:
    """The state of one SPRT after `n` trials.

    Attributes:
        decision: `accept_h0` once the log-likelihood ratio is at or below `lower`, `accept_h1`
            once it is at or above `upper`, otherwise `continue` (also below the minimum sample).
        llr: The log-likelihood ratio of H1 against H0.
        lower: Wald's acceptance boundary for H0, `log(beta / (1 - alpha))`.
        upper: Wald's acceptance boundary for H1, `log((1 - beta) / alpha)`.
        n: Trials seen (`wins + losses`).
    """

    decision: SprtDecision
    llr: float
    lower: float
    upper: float
    n: int


def _count(name: str, value: int) -> int:
    """Return `value` as a non-negative int; a float (even a whole one) raises TypeError."""
    number = operator.index(value)
    if number < 0:
        raise ValueError(f"{name} must be >= 0, got {number}")
    return number


def _rate(name: str, value: float) -> float:
    if not 0.0 < value < 1.0:
        raise ValueError(f"{name} must be in (0, 1), got {value}")
    return value


def sprt_llr(wins: int, losses: int, p1: float, p0: float = 0.5) -> float:
    """Return Wald's log-likelihood ratio of H1 (`p = p1`) against H0 (`p = p0`).

    `wins * log(p1 / p0) + losses * log((1 - p1) / (1 - p0))`.

    Args:
        wins: Successes so far.
        losses: Failures so far.
        p1: The rate under H1.
        p0: The rate under H0.

    Returns:
        The log-likelihood ratio.

    Raises:
        TypeError: A count that is not an integer.
        ValueError: A negative count, or a rate outside (0, 1).
    """
    w, f = _count("wins", wins), _count("losses", losses)
    p1, p0 = _rate("p1", p1), _rate("p0", p0)
    return w * math.log(p1 / p0) + f * math.log((1.0 - p1) / (1.0 - p0))


def sprt(
    wins: int, losses: int, *, p1: float, p0: float = 0.5, alpha: float = 0.05, beta: float = 0.20, min_n: int = 0
) -> Sprt:
    """Return the state of Wald's SPRT of a Bernoulli rate after `wins` and `losses`.

    Args:
        wins: Successes so far.
        losses: Failures so far.
        p1: The rate under H1 (the alternative worth detecting); must differ from `p0`.
        p0: The rate under H0.
        alpha: The probability of accepting H1 when H0 holds.
        beta: The probability of accepting H0 when H1 holds.
        min_n: Below this many trials the decision is `continue` whatever the ratio says, so a
            short hot or cold run cannot decide.

    Returns:
        The decision, the ratio and both boundaries. H0 is checked first; the two cannot both hold.

    Raises:
        TypeError: A count that is not an integer.
        ValueError: A negative count, a rate or error rate outside (0, 1), `p1 == p0`, or
            `alpha + beta >= 1` (the boundaries would cross).
    """
    if p1 == p0:
        raise ValueError("p1 must differ from p0")
    alpha, beta = _rate("alpha", alpha), _rate("beta", beta)
    if alpha + beta >= 1.0:
        raise ValueError(f"alpha + beta must be < 1, got {alpha} + {beta}")
    llr = sprt_llr(wins, losses, p1, p0)
    n = _count("wins", wins) + _count("losses", losses)
    lower, upper = math.log(beta / (1.0 - alpha)), math.log((1.0 - beta) / alpha)
    decision: SprtDecision = "continue"
    if n >= _count("min_n", min_n):
        if llr <= lower:
            decision = "accept_h0"
        elif llr >= upper:
            decision = "accept_h1"
    return Sprt(decision, llr, lower, upper, n)


def mde_rate(n: int, *, z: float = 1.645, p0: float = 0.5) -> float | None:
    """Return the minimum detectable rate at `n` trials: `p0 + z * sqrt(p0 (1 - p0) / n)`, at most 1.

    Print it beside any verdict on a small sample: a comparison that can only detect a rate this far
    from `p0` is a coarse filter, not inference. With `z` the test's own critical value (the
    default) this is the rate detected HALF the time (50% power); for power `1 - beta` pass
    `z = z_alpha + z_beta` (1.645 + 0.842 for 80% power at a one-sided 5%).

    Args:
        n: Trials.
        z: The normal quantile, finite and positive; the default is the one-sided 95% critical value
            to three places (`statistics.NormalDist().inv_cdf(0.95)` is 1.64485).
        p0: The null rate.

    Returns:
        The rate, or None below 2 trials.

    Raises:
        TypeError: A count that is not an integer.
        ValueError: A negative count, `p0` outside (0, 1), or `z` not finite and positive.
    """
    if not (math.isfinite(z) and z > 0.0):
        raise ValueError(f"z must be finite and > 0, got {z}")
    trials, p0 = _count("n", n), _rate("p0", p0)
    if trials < 2:
        return None
    return min(1.0, p0 + z * math.sqrt(p0 * (1.0 - p0) / trials))


def look_reached(n: int, looks: Sequence[int]) -> int | None:
    """Return the largest pre-registered look boundary at or below `n`, or None below the first.

    A group-sequential design evaluates only at its looks; between them a result carries forward.

    Args:
        n: The sample so far.
        looks: The pre-registered boundaries, in any order.

    Returns:
        The boundary reached, or None.

    Raises:
        TypeError: A count or boundary that is not an integer.
    """
    size = operator.index(n)
    reached = [b for b in map(operator.index, looks) if size >= b]
    return max(reached) if reached else None


def cusum_below(xs: Sequence[float], target: float, sigma: float, k: float = 0.5) -> float | None:
    """Return Page's one-sided CUSUM of a shortfall: `S_t = max(0, S_{t-1} + (target - x_t) / sigma - k)`.

    It accumulates only while the observations fall short of `target` by more than `k` standard
    deviations; a series at or above the target decays it back to 0. Compare the result with a
    decision interval `h` (a common choice is `h = 5`, `k = 0.5`).

    Args:
        xs: The observations, in time order.
        target: The mean expected under no change.
        sigma: The standard deviation to standardise by.
        k: The allowance (reference value), in standard deviations.

    Returns:
        The statistic after the last observation (0.0 for an empty series), or None when `sigma`
        is not positive or any input is not finite.
    """
    if not math.isfinite(sigma) or sigma <= 0.0 or not math.isfinite(target) or not math.isfinite(k):
        return None
    if not all(map(math.isfinite, xs)):
        return None
    s = 0.0
    for x in xs:
        s = max(0.0, s + (target - x) / sigma - k)
    return s


__all__ = ["Sprt", "SprtDecision", "cusum_below", "look_reached", "mde_rate", "sprt", "sprt_llr"]
