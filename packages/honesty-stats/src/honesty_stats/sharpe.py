"""The Probabilistic and Deflated Sharpe Ratios, and the minimum track-record length.

A candidate picked as the best of N trials must clear the Sharpe ratio a lucky null would have
produced as its maximum. These are the tests of that (Bailey and Lopez de Prado, "The
Probabilistic Sharpe Ratio", 2012, and "The Deflated Sharpe Ratio", 2014):

- `SE(SR) = sqrt((1 - g3*SR + ((g4 - 1) / 4) * SR^2) / (T - 1))`, the Mertens / Lo standard error;
- `PSR(SR*) = Phi((SR - SR*) / SE(SR))`;
- `SR0 = sqrt(V) * ((1 - c) * Phi^-1(1 - 1/N) + c * Phi^-1(1 - 1/(N e)))`, the expected
  maximum of N null estimates (two-term Euler form, `c` the Euler-Mascheroni constant), with V
  the cross-trial variance (ddof=1) of the N candidates' Sharpe ratios; N <= 1 means no selection
  and `SR0 = 0`;
- `DSR = PSR(SR0)`;
- `MinTRL(SR*) = 1 + (1 - g3*SR + ((g4 - 1) / 4) * SR^2) * (z_{1-alpha} / (SR - SR*))^2`.

Every quantity is PER OBSERVATION, not annualised. `g3` is the sample skew and `g4` the FULL
(non-excess) kurtosis, 3 for a normal series (`scipy.stats.kurtosis(fisher=False)`). `T` is the
EFFECTIVE observation count: pass an overlap-corrected count where the observations overlap, the
raw length for independent ones. No library in the ecosystem implements these on scipy alone, so
the formulas are here, on `scipy.stats.norm`.

Two readings of a LIVE track record sit beside them: `psr_persistence`, how long the expanding-window
PSR has sat below a floor (one bad print is not a breach), and `min_trl_count`, the MinTRL as a
whole number of observations, never below a stated floor, and None where the formula has no answer.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, TypedDict

from scipy import stats

from honesty_stats import basic, multitest

if TYPE_CHECKING:
    from collections.abc import Sequence

EULER_MASCHERONI = multitest.EULER_MASCHERONI
#: The full (non-excess) kurtosis of a normal distribution.
GAUSS_KURT = 3.0


class GateResult(TypedDict):
    """One candidate's deflation check, as `gate_candidate` returns it.

    Attributes:
        sharpe: The candidate's Sharpe ratio, rounded to 4 places; None when undefined.
        sr0: The expected maximum Sharpe ratio of the trials, rounded to 4 places.
        n_trials: The size of the trial population.
        dsr: The Deflated Sharpe Ratio, rounded to 4 places; None when undefined.
        passes_dsr: Whether `dsr` reached the threshold.
    """

    sharpe: float | None
    sr0: float
    n_trials: int
    dsr: float | None
    passes_dsr: bool


def sharpe(returns: Sequence[float]) -> float | None:
    """Return the per-observation sample Sharpe ratio (ddof=1); `basic.sharpe`.

    Returns:
        The ratio, or None for fewer than two points or no spread.
    """
    return basic.sharpe(returns)


def skew_kurt(returns: Sequence[float]) -> tuple[float, float]:
    """Return `(g3, g4)`: the skew and FULL kurtosis from population (biased) moments.

    These are the PSR derivation's inputs, the values `scipy.stats.skew(bias=True)` and
    `scipy.stats.kurtosis(fisher=False, bias=True)` give, in plain sums so a degenerate sample
    returns the normal pair instead of NaN and a warning.

    Returns:
        The pair, or `(0.0, 3.0)` for fewer than two points or no spread.
    """
    n = len(returns)
    if n < 2:
        return 0.0, GAUSS_KURT
    mu = sum(returns) / n
    m2 = sum((r - mu) ** 2 for r in returns) / n
    if m2 <= 0:
        return 0.0, GAUSS_KURT
    m3 = sum((r - mu) ** 3 for r in returns) / n
    m4 = sum((r - mu) ** 4 for r in returns) / n
    return m3 / m2**1.5, m4 / m2**2


def sharpe_se(sr: float, t_eff: float, g3: float = 0.0, g4: float = GAUSS_KURT) -> float | None:
    """Return the standard error of a Sharpe estimate (Mertens / Lo, non-normal returns).

    Args:
        sr: The Sharpe estimate.
        t_eff: The effective number of observations.
        g3: Skew.
        g4: Full kurtosis.

    Returns:
        `sqrt((1 - g3*sr + ((g4 - 1) / 4) * sr^2) / (t_eff - 1))`, or None when `t_eff <= 1` or
        the bracket is not positive (extreme skew or kurtosis at a large `|sr|`: unusable).
    """
    if t_eff <= 1.0:
        return None
    bracket = 1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * sr * sr
    if bracket <= 0.0:
        return None
    return math.sqrt(bracket / (t_eff - 1.0))


def psr(sr: float, t_eff: float, sr_star: float = 0.0, g3: float = 0.0, g4: float = GAUSS_KURT) -> float | None:
    """Return the Probabilistic Sharpe Ratio, `P(true SR > sr_star)` given the estimate.

    Args:
        sr: The Sharpe estimate.
        t_eff: The effective number of observations.
        sr_star: The benchmark; 0 tests "has any skill".
        g3: Skew.
        g4: Full kurtosis.

    Returns:
        `Phi((sr - sr_star) / SE(sr))`, or None where the standard error is undefined.
    """
    se = sharpe_se(sr, t_eff, g3, g4)
    if se is None or se <= 0.0:  # an infinite t_eff underflows the error to 0.0
        return None
    return float(stats.norm.cdf((sr - sr_star) / se))


def sr0_from_variance(v: float, n: float) -> float:
    """Return SR0 from a known cross-trial Sharpe variance `v` over `n` trials.

    `n` may be fractional (`trials.effective_trials`); it is never floored, which would always
    under-deflate.

    Returns:
        The expected maximum of `n` null estimates; 0.0 when `n <= 1` or `v <= 0` (no selection,
        no deflation); NaN for a NaN `n`.
    """
    if n <= 1 or v <= 0.0:
        return 0.0
    return math.sqrt(v) * multitest.expected_max_z(n)


def expected_max_sharpe(sharpes: Sequence[float], n_trials: float | None = None) -> float | None:
    """Return SR0, the Sharpe ratio to EXPECT as the maximum of N null trials.

    Args:
        sharpes: The candidates' Sharpe estimates; their ddof=1 variance is V.
        n_trials: The effective number of independent trials (fractional allowed, never floored);
            defaults to `len(sharpes)`.

    Returns:
        SR0 (0.0 when N <= 1 or V is 0), or None for fewer than two candidates (V undefined).
    """
    m = len(sharpes)
    if m < 2:
        return None
    mean = sum(sharpes) / m
    v = sum((s - mean) ** 2 for s in sharpes) / (m - 1)
    return sr0_from_variance(v, n_trials if n_trials is not None else m)


def deflated_sharpe(
    sr: float,
    t_eff: float,
    sharpes: Sequence[float],
    *,
    n_trials: float | None = None,
    g3: float = 0.0,
    g4: float = GAUSS_KURT,
) -> float | None:
    """Return the Deflated Sharpe Ratio, `PSR(SR0)`.

    The probability that the SELECTED candidate's true Sharpe ratio exceeds the expected maximum
    under the null. A common bar is DSR > 0.95.

    Args:
        sr: The selected candidate's Sharpe estimate.
        t_eff: Its effective number of observations.
        sharpes: Every candidate's Sharpe estimate, the population it was selected from.
        n_trials: The effective number of independent trials; defaults to `len(sharpes)`.
        g3: The selected series' skew.
        g4: Its full kurtosis.

    Returns:
        The DSR, or None where SR0 or the PSR is undefined.
    """
    sr0 = expected_max_sharpe(sharpes, n_trials)
    if sr0 is None:
        return None
    return psr(sr, t_eff, sr_star=sr0, g3=g3, g4=g4)


def min_trl_psr(
    sr: float, sr_star: float = 0.0, *, alpha: float = 0.05, g3: float = 0.0, g4: float = GAUSS_KURT
) -> float | None:
    """Return the minimum track-record length for `sr` to exceed `sr_star` at confidence `1 - alpha`.

    Args:
        sr: The Sharpe estimate.
        sr_star: The benchmark.
        alpha: The one-sided significance level.
        g3: Skew.
        g4: Full kurtosis.

    Returns:
        The effective number of observations needed, or None when `sr <= sr_star` (no length ever
        clears the bar) or the variance bracket is not positive (the standard error is undefined
        there, as in `sharpe_se`, and the formula would give a length below 1).
    """
    if sr <= sr_star:
        return None
    bracket = 1.0 - g3 * sr + ((g4 - 1.0) / 4.0) * sr * sr
    if bracket <= 0.0:
        return None
    z = float(stats.norm.ppf(1.0 - alpha))
    return 1.0 + bracket * (z / (sr - sr_star)) ** 2


def gate_candidate(returns: Sequence[float], trial_sharpes: Sequence[float], *, threshold: float = 0.95) -> GateResult:
    """Check one candidate's raw outcome series against the trials it was selected from.

    Args:
        returns: The candidate's per-period outcomes; `T = len(returns)`, with the series' own skew
            and kurtosis.
        trial_sharpes: The deflation population; fewer than two means no selection and SR0 = 0.
        threshold: The DSR the candidate must reach.

    Returns:
        Its Sharpe ratio, SR0, the trial count, the DSR and whether it passes (`GateResult`).
    """
    sr = sharpe(returns)
    sr0 = expected_max_sharpe(trial_sharpes) or 0.0
    dsr = None
    if sr is not None:
        g3, g4 = skew_kurt(returns)
        dsr = psr(sr, float(len(returns)), sr_star=sr0, g3=g3, g4=g4)
    return {
        "sharpe": round(sr, 4) if sr is not None else None,
        "sr0": round(sr0, 4),
        "n_trials": len(trial_sharpes),
        "dsr": round(dsr, 4) if dsr is not None else None,
        "passes_dsr": bool(dsr is not None and dsr >= threshold),
    }


def psr_persistence(
    returns: Sequence[float], threshold: float = 0.5, *, min_n: int = 3
) -> tuple[float | None, int | None]:
    """Return the current PSR(0) and how many trailing observations its expanding window sat below `threshold`.

    For each prefix of at least `min_n` observations, PSR(0) is computed on that prefix (sample
    Sharpe, `t_eff` the prefix length, normal moments). The count is the run of consecutive
    prefixes, ending at the last, whose PSR is below `threshold`; a prefix whose PSR is undefined
    (no spread) breaks the run.

    Args:
        returns: The per-observation outcomes, in time order.
        threshold: The floor, finite.
        min_n: The shortest prefix with a PSR, at least 2.

    Returns:
        `(PSR(0) of the whole series, run length)`; `(None, None)` for fewer than `min_n`
        observations or a non-finite one (unknown, not a run of 0). The PSR is None, with a run of
        0, when the whole series has no spread.

    Raises:
        ValueError: `min_n < 2`, or a non-finite `threshold` (no PSR would ever sit below NaN).
    """
    if min_n < 2:
        raise ValueError(f"psr_persistence: min_n must be >= 2, got {min_n}")
    if not math.isfinite(threshold):
        raise ValueError(f"psr_persistence: threshold must be finite, got {threshold}")
    if len(returns) < min_n or not all(map(math.isfinite, returns)):
        return None, None
    persist, current = 0, None
    for i in range(min_n, len(returns) + 1):
        sr = sharpe(returns[:i])
        current = psr(sr, float(i)) if sr is not None else None
        persist = persist + 1 if (current is not None and current < threshold) else 0
    return current, persist


def min_trl_count(
    sr: float, *, floor: int, sr_star: float = 0.0, alpha: float = 0.05, g3: float = 0.0, g4: float = GAUSS_KURT
) -> int | None:
    """Return `min_trl_psr` rounded up to whole observations, and never below `floor`.

    Where the formula has no answer (`sr <= sr_star`: no length ever clears the bar; an undefined
    standard error; a non-finite input or `alpha` outside (0, 1)) the result is None, never `floor`:
    a series that can never clear the bar must not read as one that needs only the minimum.

    Args:
        sr: The Sharpe estimate (per observation).
        floor: The fewest observations ever required.
        sr_star: The benchmark.
        alpha: The one-sided significance level.
        g3: Skew.
        g4: Full kurtosis.

    Returns:
        `max(floor, ceil(MinTRL))`, or None.
    """
    if not all(map(math.isfinite, (sr, sr_star, g3, g4))) or not 0.0 < alpha < 1.0:
        return None
    trl = min_trl_psr(sr, sr_star, alpha=alpha, g3=g3, g4=g4)
    if trl is None or not math.isfinite(trl):
        return None
    return max(floor, math.ceil(trl))


__all__ = [
    "EULER_MASCHERONI",
    "GAUSS_KURT",
    "GateResult",
    "deflated_sharpe",
    "expected_max_sharpe",
    "gate_candidate",
    "min_trl_count",
    "min_trl_psr",
    "psr",
    "psr_persistence",
    "sharpe",
    "sharpe_se",
    "skew_kurt",
    "sr0_from_variance",
]
