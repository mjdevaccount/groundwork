"""Black-Scholes-Merton pricing, implied volatility and greeks for a European option, stdlib only.

Inputs: spot `s`, strike `k`, `t` the time to expiry in YEARS, `iv` the volatility as a fraction
(0.20 = 20 vol), the `right`, and the continuously compounded risk-free rate `r` and dividend
yield `q`. `r` and `q` have no defaults on purpose: they are properties of the market and the
underlying, and a silent default is a wrong number for every caller it does not fit.

Units (the convention most vendor greek feeds use, so a computed set can stand in for one):
vega and vanna per 1 vol POINT, theta and charm per CALENDAR day, rho per 1% of rate; delta and
gamma per 1.0 of spot. Every function returns None on input it cannot price (a non-positive
spot, strike, time or vol, an unknown right) rather than a number: unknown is None, never 0.

`implied_vol` refuses a mark outside the European no-arbitrage band (`arb_band`) instead of
fabricating a vol for it, then solves by Newton-Raphson with a bisection fallback.

Library checked: vollib (the maintained successor of py_vollib, built on Jaeckel's "Let's Be
Rational") is the reference this module is tested against; it needs numpy, scipy and pandas,
which this package's core may not import, so it is a test oracle only.
"""

from __future__ import annotations

import math
from typing import NamedTuple

from market_ports.models import OptionRight

__all__ = ["IV_HI", "IV_LO", "Greeks", "arb_band", "greeks", "implied_vol", "price", "vanna_charm"]

_SQRT_2PI = math.sqrt(2.0 * math.pi)
#: The implied-vol solver's default bracket: 0.01 vol to 500 vol.
IV_LO = 1e-4
IV_HI = 5.0
_VEGA_FLOOR = 1e-8
_BAND_SLACK = 1e-6


class Greeks(NamedTuple):
    """The full greek set at one volatility, unrounded (units in the module docstring)."""

    iv: float
    delta: float
    gamma: float
    theta: float
    vega: float
    rho: float
    vanna: float
    charm: float


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT_2PI


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _d1_d2(s: float, k: float, t: float, iv: float, *, r: float, q: float) -> tuple[float, float]:
    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * iv * iv) * t) / (iv * sqrt_t)
    return d1, d1 - iv * sqrt_t


def _valid(s: float | None, k: float | None, t: float | None, iv: float | None = 1.0) -> bool:
    return bool(s and k and t and iv and s > 0 and k > 0 and t > 0 and iv > 0)


def _is_right(right: OptionRight | str) -> bool:
    return right in (OptionRight.CALL, OptionRight.PUT)


def price(s: float, k: float, t: float, iv: float, right: OptionRight | str, *, r: float, q: float) -> float | None:
    """The Black-Scholes-Merton price; None on input it cannot price."""
    if not _valid(s, k, t, iv) or not _is_right(right):
        return None
    return _price(s, k, t, iv, right, r=r, q=q)


def _price(s: float, k: float, t: float, iv: float, right: OptionRight | str, *, r: float, q: float) -> float:
    """`price` on inputs already known valid (the solver's inner loop)."""
    d1, d2 = _d1_d2(s, k, t, iv, r=r, q=q)
    disc_q = math.exp(-q * t)
    disc_r = math.exp(-r * t)
    if right == OptionRight.CALL:
        return s * disc_q * _norm_cdf(d1) - k * disc_r * _norm_cdf(d2)
    return k * disc_r * _norm_cdf(-d2) - s * disc_q * _norm_cdf(-d1)


def _vega_raw(s: float, t: float, d1: float, q: float) -> float:
    """Vega in price units per 1.0 of vol (not per point): the solver's derivative."""
    return s * math.exp(-q * t) * _norm_pdf(d1) * math.sqrt(t)


def arb_band(s: float, k: float, t: float, right: OptionRight | str, *, r: float, q: float) -> tuple[float, float]:
    """The European no-arbitrage band `[floor, ceiling)` for one option's price.

    The floor is the discounted intrinsic (the vol -> 0 limit), the ceiling the vol -> infinity
    supremum, never attained, so a mark AT the ceiling is off-arbitrage too:

    * call: `max(0, S e^-qt - K e^-rt) <= C < S e^-qt`
    * put: `max(0, K e^-rt - S e^-qt) <= P < K e^-rt` (a deep in-the-money put may exceed S)
    """
    disc_q, disc_r = math.exp(-q * t), math.exp(-r * t)
    if right == OptionRight.CALL:
        return max(0.0, s * disc_q - k * disc_r), s * disc_q
    return max(0.0, k * disc_r - s * disc_q), k * disc_r


def implied_vol(
    mark: float,
    s: float,
    k: float,
    t: float,
    right: OptionRight | str,
    *,
    r: float,
    q: float,
    lo: float = IV_LO,
    hi: float = IV_HI,
    tol: float = 1e-6,
    max_iter: int = 60,
) -> float | None:
    """The volatility at which `price` equals `mark`, or None.

    None when the mark is not positive, lies outside `arb_band`, or the solve does not converge
    inside `[lo, hi]`. A stale mark yields a stale vol: freshness is the caller's to gate.

    Raises:
        ValueError: a bracket that is not `0 < lo < hi`.
    """
    if not 0 < lo < hi:
        raise ValueError(f"the vol bracket must be 0 < lo < hi, not [{lo}, {hi}]")
    if not _valid(s, k, t) or mark is None or mark <= 0 or not _is_right(right):
        return None
    floor, ceiling = arb_band(s, k, t, right, r=r, q=q)
    if mark < floor - _BAND_SLACK or mark >= ceiling:
        return None
    iv = 0.20  # Newton from an at-the-money-ish seed; bisect if it leaves the bracket
    for _ in range(max_iter):
        diff = _price(s, k, t, iv, right, r=r, q=q) - mark
        if abs(diff) < tol:
            return iv if lo <= iv <= hi else None
        d1, _ = _d1_d2(s, k, t, iv, r=r, q=q)
        v = _vega_raw(s, t, d1, q)
        if v < _VEGA_FLOOR:
            break
        iv -= diff / v
        if not (lo <= iv <= hi):
            break
    plo, phi = _price(s, k, t, lo, right, r=r, q=q), _price(s, k, t, hi, right, r=r, q=q)
    if (plo - mark) * (phi - mark) > 0:
        return None
    a, b = lo, hi
    for _ in range(max_iter):
        m = 0.5 * (a + b)
        pm = _price(s, k, t, m, right, r=r, q=q)
        if abs(pm - mark) < tol:
            return m
        if (pm - mark) * (plo - mark) < 0:
            b = m
        else:
            a, plo = m, pm
    return 0.5 * (a + b)


def vanna_charm(
    s: float, k: float, t: float, iv: float, right: OptionRight | str, *, r: float, q: float
) -> tuple[float, float] | None:
    """`(vanna, charm)`, unrounded: d(delta)/d(vol) per vol point, d(delta)/d(time) per day."""
    if not _valid(s, k, t, iv) or not _is_right(right):
        return None
    sqrt_t = math.sqrt(t)
    d1, d2 = _d1_d2(s, k, t, iv, r=r, q=q)
    disc_q = math.exp(-q * t)
    pdf = _norm_pdf(d1)
    vanna = (-disc_q * pdf * d2 / iv) / 100.0
    common = disc_q * pdf * (2 * (r - q) * t - d2 * iv * sqrt_t) / (2 * t * iv * sqrt_t)
    if right == OptionRight.CALL:
        charm = (q * disc_q * _norm_cdf(d1) - common) / 365.0
    else:
        charm = (-q * disc_q * _norm_cdf(-d1) - common) / 365.0
    return vanna, charm


def greeks(s: float, k: float, t: float, iv: float, right: OptionRight | str, *, r: float, q: float) -> Greeks | None:
    """Every greek at `iv`, unrounded; None on input it cannot price."""
    vc = vanna_charm(s, k, t, iv, right, r=r, q=q)
    if vc is None:
        return None
    sqrt_t = math.sqrt(t)
    d1, d2 = _d1_d2(s, k, t, iv, r=r, q=q)
    disc_q, disc_r = math.exp(-q * t), math.exp(-r * t)
    pdf = _norm_pdf(d1)
    gamma = disc_q * pdf / (s * iv * sqrt_t)
    vega = s * disc_q * pdf * sqrt_t / 100.0
    theta_base = -s * disc_q * pdf * iv / (2 * sqrt_t)
    if right == OptionRight.CALL:
        delta = disc_q * _norm_cdf(d1)
        theta = (theta_base - r * k * disc_r * _norm_cdf(d2) + q * s * disc_q * _norm_cdf(d1)) / 365.0
        rho = k * t * disc_r * _norm_cdf(d2) / 100.0
    else:
        delta = -disc_q * _norm_cdf(-d1)
        theta = (theta_base + r * k * disc_r * _norm_cdf(-d2) - q * s * disc_q * _norm_cdf(-d1)) / 365.0
        rho = -k * t * disc_r * _norm_cdf(-d2) / 100.0
    vanna, charm = vc
    return Greeks(iv, delta, gamma, theta, vega, rho, vanna, charm)
