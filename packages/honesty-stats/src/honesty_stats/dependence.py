"""Serial dependence: how many independent observations an autocorrelated series is worth.

- `effective_n_pair`: the count behind a CORRELATION of two series (Bartlett's product kernel).
- `effective_n_mean`: the count behind the MEAN or proportion of one series.
- `optimal_block_length`: the stationary bootstrap's mean block length (Politis and White 2004,
  with the Patton, Politis and White 2009 correction).
- `stationary_bootstrap_mean_ci`, `block_bootstrap_mean_ci`: a percentile interval on a mean that
  widens with the dependence (`[arch]` extra).

Checked before writing: statsmodels' `acf` computes the same biased autocorrelations, but none of
numpy, scipy or statsmodels turns them into a Bartlett variance-inflation count, and statsmodels is
no dependency of this package. `arch.bootstrap.optimal_block_length` implements the same estimator
with two rules this one does not have (a sample of at least 11 rows, and the block length capped
at `ceil(min(3 sqrt(n), n / 3))`), so its values differ on short or persistent series; this
estimator is the one the interval functions and `mcs` use, and it needs no extra.

Invariants:
    - Importing this module loads the standard library only; the intervals import `arch` (and
      numpy) when called.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def _finite(xs: Sequence[float]) -> bool:
    return all(math.isfinite(x) for x in xs)


def _autocorr_at(zs: Sequence[float], mean: float, var: float, k: int) -> float:
    # The BIASED autocovariance (divide by n, not n - k), on purpose: the Box-Jenkins estimator
    # keeps the sequence positive semi-definite, so the Bartlett factor never goes non-physical, at
    # the cost of attenuating rho(k) by (n - k) / n. The "unbiased" form can yield a factor below 1
    # (a spurious confidence GAIN).
    n = len(zs)
    return (sum((zs[i] - mean) * (zs[i - k] - mean) for i in range(k, n)) / n) / var


def effective_n_pair(xs: Sequence[float], ys: Sequence[float], max_lag: int) -> float:
    """Return the overlap-deflated count behind a sample correlation of `xs` and `ys`.

    Under serial dependence the variance of a sample correlation inflates by Bartlett's (1946)
    product-of-autocorrelations factor

        VIF = 1 + 2 * sum_{k=1..L} (1 - k / (L + 1)) * rho_x(k) * rho_y(k)

    using BOTH series' autocorrelations (a persistent `xs` with `rho_x ~ 1` inflates by `rho_y`, not
    the much smaller `rho_y^2` an outcome-only deflation implies). VIF is floored at 1, so the count
    only ever shrinks.

    Args:
        xs: The first series.
        ys: The second series, aligned to `xs`.
        max_lag: The kernel's lag window L (capped at n - 1); 0 means independent rows.

    Returns:
        `n / VIF`; the raw n when n < 3, `max_lag <= 0`, the lengths differ, or a series is
        constant; NaN when a value is non-finite (unknown, never the full count).
    """
    n = len(ys)
    if n < 3 or max_lag <= 0 or len(xs) != n:
        return float(n)
    if not _finite(xs) or not _finite(ys):
        return math.nan
    mx, my = sum(xs) / n, sum(ys) / n
    vx = sum((x - mx) ** 2 for x in xs) / n
    vy = sum((y - my) ** 2 for y in ys) / n
    if vx <= 0 or vy <= 0:
        return float(n)
    lag = min(int(max_lag), n - 1)
    vif = 1.0
    for k in range(1, lag + 1):
        rx = _autocorr_at(xs, mx, vx, k)
        ry = _autocorr_at(ys, my, vy, k)
        vif += 2.0 * (1.0 - k / (lag + 1.0)) * rx * ry
    return n / max(1.0, vif)


def effective_n_mean(xs: Sequence[float], max_lag: int) -> float:
    """Return the overlap-deflated count behind the MEAN (or proportion) of one series.

    The single-series Bartlett factor `VIF = 1 + 2 * sum_k (1 - k / (L + 1)) * rho(k)` uses the
    series' OWN autocorrelation, not `rho(k)^2`: `effective_n_pair(xs, xs)` squares it and
    under-deflates a persistent series. VIF is floored at 1.

    Args:
        xs: The series.
        max_lag: The kernel's lag window L (capped at n - 1); 0 means independent rows.

    Returns:
        `n / VIF`; the raw n when n < 3, `max_lag <= 0`, or the series is constant; NaN when a
        value is non-finite (unknown, never the full count).
    """
    n = len(xs)
    if n < 3 or max_lag <= 0:
        return float(n)
    if not _finite(xs):
        return math.nan
    mx = sum(xs) / n
    vx = sum((x - mx) ** 2 for x in xs) / n
    if vx <= 0:
        return float(n)
    lag = min(int(max_lag), n - 1)
    vif = 1.0
    for k in range(1, lag + 1):
        vif += 2.0 * (1.0 - k / (lag + 1.0)) * _autocorr_at(xs, mx, vx, k)
    return n / max(1.0, vif)


def _flat_top(s: float) -> float:
    s = abs(s)
    if s <= 0.5:
        return 1.0
    return 2.0 * (1.0 - s) if s <= 1.0 else 0.0


def optimal_block_length(series: Sequence[float]) -> float:
    """Return the stationary bootstrap's expected block length, chosen from the autocorrelation.

    About 1 for independent data (the bootstrap degenerates to the ordinary resample), growing with
    persistence so a resample keeps runs together. The sample autocovariances R(k) pick the cutoff
    lag m (the first lag past which |rho| stays below `2 sqrt(log10 n / n)` for K_N consecutive
    lags); the flat-top bandwidth is M = 2m; then `b = (2 g^2 / D)^(1/3) n^(1/3)` with
    `g = sum lambda(k/M) |k| R(k)` and `D = 2 (sum lambda(k/M) R(k))^2`.

    Args:
        series: The time-ordered series.

    Returns:
        The block length, in [1, n]; 1.0 for fewer than 4 points or a constant series; NaN when a
        value is non-finite (`mcs.arch_block_size` refuses it).
    """
    n = len(series)
    if n < 4:
        return 1.0
    if not _finite(series):
        return math.nan
    mean = sum(series) / n
    xs = [v - mean for v in series]
    var = sum(v * v for v in xs) / n
    if var <= 0:
        return 1.0
    kn = max(5, math.ceil(math.sqrt(math.log10(n))))  # the consecutive-lag window
    mmax = math.ceil(math.sqrt(n)) + kn
    rk = [0.0] * (mmax + 1)  # autocovariance R(k), k = 0..mmax
    rk[0] = var
    for k in range(1, mmax + 1):
        rk[k] = (sum(xs[t] * xs[t + k] for t in range(n - k)) / n) if k < n else 0.0
    rho = [rk[k] / var for k in range(mmax + 1)]
    bound = 2.0 * math.sqrt(math.log10(n) / n)
    m_hat = mmax
    for m in range(1, mmax - kn + 1):
        if all(abs(rho[m + 1 + i]) < bound for i in range(kn)):
            m_hat = m
            break
    m_band = min(2 * m_hat, mmax)
    g_hat = d_sum = 0.0
    for k in range(-m_band, m_band + 1):
        w = _flat_top(k / m_band)
        rkk = rk[abs(k)]
        g_hat += w * abs(k) * rkk
        d_sum += w * rkk
    d_sb = 2.0 * d_sum * d_sum
    if d_sb <= 0:
        return 1.0
    b = float((2.0 * g_hat * g_hat / d_sb) ** (1.0 / 3.0) * n ** (1.0 / 3.0))
    return max(1.0, min(b, float(n)))


def stationary_bootstrap_mean_ci(
    series: Sequence[float], *, n_boot: int = 2000, lo: float = 5.0, hi: float = 95.0, seed: int = 0xED6E
) -> tuple[float, float] | None:
    """Return a percentile interval on the MEAN of a time-ordered, autocorrelated series.

    The stationary bootstrap (Politis and Romano 1994) resamples circular blocks of geometric length
    with mean `optimal_block_length`, so dependence is kept at whatever lag it persists and the
    interval widens honestly. `arch.bootstrap.StationaryBootstrap` draws the resample; percentiles
    are numpy's linear interpolation. Needs the `[arch]` extra.

    Args:
        series: The time-ordered series.
        n_boot: The number of bootstrap draws.
        lo: The lower percentile (0-100).
        hi: The upper percentile (0-100).
        seed: The generator seed; the same series gives the same interval.

    Returns:
        `(lo, hi)`, or None for fewer than 2 observations or a non-finite value.
    """
    n = len(series)
    if n < 2 or not _finite(series):
        return None
    import numpy as np
    from arch.bootstrap import StationaryBootstrap

    block = optimal_block_length(series)
    # the stationary bootstrap's MEAN block length is a float (arch types it int; SPA/StepM/MCS need one)
    bs = StationaryBootstrap(block, np.asarray(series, dtype=float), seed=seed)  # type: ignore[arg-type]
    means = bs.apply(np.mean, reps=n_boot).ravel()
    q_lo, q_hi = np.percentile(means, [lo, hi])
    return (float(q_lo), float(q_hi))


def block_bootstrap_mean_ci(
    blocks: Sequence[Sequence[float]], *, n_boot: int = 2000, lo: float = 5.0, hi: float = 95.0, seed: int = 0xED6E
) -> tuple[float, float] | None:
    """Return `stationary_bootstrap_mean_ci` over time-ordered blocks, flattened in order.

    Resampling whole blocks as independent units makes the interval too tight when dependence
    crosses block boundaries; flattening and letting `optimal_block_length` pick the scale does not.
    Needs the `[arch]` extra.

    Args:
        blocks: The time-ordered blocks (empty blocks are skipped).
        n_boot: The number of bootstrap draws.
        lo: The lower percentile (0-100).
        hi: The upper percentile (0-100).
        seed: The generator seed.

    Returns:
        `(lo, hi)`, or None with fewer than 2 non-empty blocks.
    """
    nonempty = [b for b in blocks if b]
    if len(nonempty) < 2:
        return None
    series = [x for b in nonempty for x in b]
    return stationary_bootstrap_mean_ci(series, n_boot=n_boot, lo=lo, hi=hi, seed=seed)


__all__ = [
    "block_bootstrap_mean_ci",
    "effective_n_mean",
    "effective_n_pair",
    "optimal_block_length",
    "stationary_bootstrap_mean_ci",
]
