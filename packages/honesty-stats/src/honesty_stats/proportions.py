"""Two proportions compared, and the bar a sentinel sets for a measured lift.

- `z_two_sided`: the normal quantile of a two-sided `(1 - alpha)` interval.
- `two_prop_lift`: the difference of two independent proportions (a pool against its matched
  control) with a Wald interval and the one-sided p-value for a positive lift.
- `sentinel_bar`: a percentile of the bootstrapped MEAN of a sentinel's lifts. A sentinel is a
  control known to carry no signal (a random clock, a shuffled label); a real read has to beat
  the sentinel's luck, not just zero, because a tuned selection ties a random one surprisingly often.

`statsmodels.stats.proportion.confint_proportions_2indep(method="wald")` and
`test_proportions_2indep(method="wald")` were checked: they compute the same unpooled Wald interval
and z statistic, but bring statsmodels and pandas into a numpy-and-scipy package, and return NaN
where both pools sit at 0 or 1. Here the variance is floored at 1e-12 there instead, so the lift is
still reported, with an interval of about zero width. The quantile is the standard library's
`statistics.NormalDist` (exact to float precision), so this module needs no scipy.

Invariants:
    - Importing this module loads the standard library only.
    - `sentinel_bar` is deterministic: the same lifts and seed give the same bar on every run.
"""

from __future__ import annotations

import hashlib
import math
import operator
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

#: The variance floor of `two_prop_lift`, so a pair of pools at 0 or 1 keeps a finite z.
VARIANCE_FLOOR = 1e-12


@dataclass(frozen=True)
class Lift:
    """A pool's rate against its control's, with a Wald interval on the difference.

    Attributes:
        rate: The pool's rate, `hits / n`.
        base_rate: The control's rate, `base_hits / base_n`.
        lift: `rate - base_rate`.
        lo: The interval's lower end.
        hi: The interval's upper end.
        alpha: The interval is two-sided at `1 - alpha`.
        p_one_sided: `P(Z >= lift / se)` under no lift: the one-sided p-value for a positive lift.
        n: The pool's size.
        base_n: The control's size.
    """

    rate: float
    base_rate: float
    lift: float
    lo: float
    hi: float
    alpha: float
    p_one_sided: float
    n: int
    base_n: int


def z_two_sided(alpha: float) -> float:
    """Return the normal quantile of a two-sided `(1 - alpha)` interval, `Phi^-1(1 - alpha / 2)`.

    Args:
        alpha: The two-sided level.

    Returns:
        The quantile.

    Raises:
        ValueError: `alpha` outside (0, 1).
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha out of range: {alpha}")
    return NormalDist().inv_cdf(1.0 - alpha / 2.0)


def two_prop_lift(hits: int, n: int, base_hits: int, base_n: int, *, alpha: float = 0.05) -> Lift | None:
    """Return the lift of a pool's rate over its control's, with a `(1 - alpha)` Wald interval.

    The standard error is unpooled, `sqrt(p1 (1 - p1) / n + p0 (1 - p0) / base_n)`, floored at
    `sqrt(VARIANCE_FLOOR)`.

    Args:
        hits: Successes in the pool.
        n: The pool's size.
        base_hits: Successes in the control.
        base_n: The control's size.
        alpha: The interval's two-sided level.

    Returns:
        The lift, or None when either pool is empty or a count of successes is outside `[0, size]`:
        a rate without its control is no comparison.

    Raises:
        TypeError: A count that is not an integer.
        ValueError: `alpha` outside (0, 1).
    """
    z = z_two_sided(alpha)
    h, size, bh, bsize = (operator.index(v) for v in (hits, n, base_hits, base_n))
    if size <= 0 or bsize <= 0 or not 0 <= h <= size or not 0 <= bh <= bsize:
        return None
    p1, p0 = h / size, bh / bsize
    lift = p1 - p0
    se = math.sqrt(max(p1 * (1 - p1) / size + p0 * (1 - p0) / bsize, VARIANCE_FLOOR))
    p_one_sided = 0.5 * math.erfc(lift / se / math.sqrt(2.0))
    return Lift(p1, p0, lift, lift - z * se, lift + z * se, alpha, p_one_sided, size, bsize)


#: The multiplier and increment of `sentinel_bar`'s 64-bit linear congruential generator (Knuth's MMIX).
_LCG_A = 6364136223846793005
_LCG_C = 1442695040888963407


def sentinel_bar(
    lifts: Sequence[float], *, pctile: float = 95.0, boot: int = 500, seed: str = "sentinel_bar"
) -> float | None:
    """Return the `pctile`-th percentile of the bootstrapped mean of a sentinel's lifts.

    Each of `boot` resamples draws `len(lifts)` lifts with replacement and takes their mean; the
    bar is the resample means' order statistic at `round(pctile / 100 * (boot - 1))`. The resamples
    come from a 64-bit LCG seeded by the first 8 bytes of `sha256(seed)`, so the bar is reproducible
    from its inputs alone, on any platform and library version (numpy's `Generator` makes no such
    promise across releases, NEP 19). Each index is taken from the generator's HIGH 32 bits,
    `(state >> 32) * n >> 32`: the low k bits of a power-of-two LCG cycle with period 2^k, so
    `state % n` would draw every lift exactly once per resample when `n` is a power of two (each
    resample mean then equals the sample mean, and the bar collapses onto it).

    Args:
        lifts: The sentinel's measured lifts.
        pctile: The percentile, in [0, 100].
        boot: The number of resamples, at least 1.
        seed: The resampling seed.

    Returns:
        The bar, or None for no lifts or a lift that is not finite (no bar, so nothing clears it).

    Raises:
        TypeError: `boot` is not an integer.
        ValueError: `pctile` outside [0, 100], or `boot < 1`.
    """
    if not 0.0 <= pctile <= 100.0:
        raise ValueError(f"pctile must be in [0, 100], got {pctile}")
    draws = operator.index(boot)
    if draws < 1:
        raise ValueError(f"boot must be >= 1, got {draws}")
    if len(lifts) == 0 or not all(map(math.isfinite, lifts)):
        return None
    state = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:8], "big")
    n = len(lifts)
    means: list[float] = []
    for _ in range(draws):
        acc = 0.0
        for _ in range(n):
            state = (state * _LCG_A + _LCG_C) % (1 << 64)
            acc += lifts[((state >> 32) * n) >> 32]
        means.append(acc / n)
    means.sort()
    return means[round(pctile / 100.0 * (draws - 1))]


__all__ = ["VARIANCE_FLOOR", "Lift", "sentinel_bar", "two_prop_lift", "z_two_sided"]
