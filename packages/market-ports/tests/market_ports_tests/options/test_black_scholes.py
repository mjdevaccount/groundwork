"""Black-Scholes-Merton: every output checked against vollib (the oracle), plus the refusals.

vollib is a test-only dependency (numpy/scipy/pandas, which the core may not import); a leg
without it skips the oracle tests and still runs the refusals and identities.
"""

from __future__ import annotations

import itertools
import math
from importlib import import_module
from typing import Any

import pytest

from market_ports.models import OptionRight
from market_ports.options import black_scholes as bs

R, Q = 0.045, 0.013
SPOTS = (90.0, 100.0, 112.5)
STRIKES = (80.0, 100.0, 125.0)
TIMES = (2 / 365, 30 / 365, 1.5)
VOLS = (0.08, 0.25, 0.9)
GRID = list(itertools.product(SPOTS, STRIKES, TIMES, VOLS, (OptionRight.CALL, OptionRight.PUT)))


def _vollib(module: str) -> Any:
    pytest.importorskip("vollib")
    return import_module(f"vollib.black_scholes_merton{module}")


@pytest.mark.parametrize(("s", "k", "t", "iv", "right"), GRID)
def test_price_and_greeks_match_the_oracle(s: float, k: float, t: float, iv: float, right: OptionRight) -> None:
    flag = right.value.lower()
    ref = _vollib("")
    an = _vollib(".greeks.analytical")
    got = bs.greeks(s, k, t, iv, right, r=R, q=Q)
    assert got is not None
    assert bs.price(s, k, t, iv, right, r=R, q=Q) == pytest.approx(
        ref.black_scholes_merton(flag, s, k, t, R, iv, Q), abs=1e-9
    )
    assert got.delta == pytest.approx(an.delta(flag, s, k, t, R, iv, Q), abs=1e-9)
    assert got.gamma == pytest.approx(an.gamma(flag, s, k, t, R, iv, Q), abs=1e-9)
    assert got.theta == pytest.approx(an.theta(flag, s, k, t, R, iv, Q), abs=1e-9)
    assert got.vega == pytest.approx(an.vega(flag, s, k, t, R, iv, Q), abs=1e-9)
    assert got.rho == pytest.approx(an.rho(flag, s, k, t, R, iv, Q), abs=1e-9)
    assert got.iv == iv


@pytest.mark.parametrize(("s", "k", "t", "iv", "right"), GRID)
def test_implied_vol_recovers_the_vol_the_oracle_priced(
    s: float, k: float, t: float, iv: float, right: OptionRight
) -> None:
    mark = float(_vollib("").black_scholes_merton(right.value.lower(), s, k, t, R, iv, Q))
    at = bs.greeks(s, k, t, iv, right, r=R, q=Q)
    assert at is not None
    solved = bs.implied_vol(mark, s, k, t, right, r=R, q=Q)
    if solved is None:  # only a mark that sits on its no-arbitrage floor has no vol to solve
        floor, _ = bs.arb_band(s, k, t, right, r=R, q=Q)
        assert mark - floor < 1e-6
        return
    assert bs.price(s, k, t, solved, right, r=R, q=Q) == pytest.approx(mark, abs=1e-6)
    if at.vega >= 0.01:  # the vol itself is identified only where the price moves with it
        assert solved == pytest.approx(iv, abs=1e-4)


def _bump(fn: Any, x: float, h: float) -> float:
    return (fn(x + h) - fn(x - h)) / (2 * h)


@pytest.mark.parametrize("right", [OptionRight.CALL, OptionRight.PUT])
def test_vanna_and_charm_are_the_derivatives_of_delta(right: OptionRight) -> None:
    s, k, t, iv = 100.0, 105.0, 0.1, 0.25

    def delta_at(**kw: float) -> float:
        a = {"s": s, "t": t, "iv": iv} | kw
        g = bs.greeks(a["s"], k, a["t"], a["iv"], right, r=R, q=Q)
        assert g is not None
        return g.delta

    vc = bs.vanna_charm(s, k, t, iv, right, r=R, q=Q)
    assert vc is not None
    vanna, charm = vc
    assert vanna == pytest.approx(_bump(lambda v: delta_at(iv=v), iv, 1e-5) / 100, rel=1e-5)
    assert charm == pytest.approx(-_bump(lambda x: delta_at(t=x), t, 1e-6) / 365, rel=1e-4)


def test_the_band_refuses_an_off_arbitrage_mark() -> None:
    s, k, t = 100.0, 100.0, 0.25
    floor, ceiling = bs.arb_band(s, k, t, "C", r=R, q=Q)
    assert floor == pytest.approx(s * math.exp(-Q * t) - k * math.exp(-R * t))  # r > q: an ATM call's floor
    assert bs.implied_vol(floor - 0.01, s, k, t, "C", r=R, q=Q) is None
    assert ceiling == pytest.approx(s * math.exp(-Q * t))
    assert bs.implied_vol(ceiling, s, k, t, "C", r=R, q=Q) is None
    p_floor, p_ceiling = bs.arb_band(60.0, 100.0, t, "P", r=R, q=Q)
    assert p_floor == pytest.approx(100 * math.exp(-R * t) - 60 * math.exp(-Q * t))
    assert p_ceiling == pytest.approx(100 * math.exp(-R * t))
    assert bs.implied_vol(p_floor - 0.01, 60.0, 100.0, t, "P", r=R, q=Q) is None


@pytest.mark.parametrize(
    ("s", "k", "t", "iv", "right"),
    [
        (0.0, 100.0, 0.1, 0.2, "C"),
        (100.0, -1.0, 0.1, 0.2, "C"),
        (100.0, 100.0, 0.0, 0.2, "P"),
        (100.0, 100.0, 0.1, 0.0, "P"),
        (100.0, 100.0, 0.1, 0.2, "X"),
    ],
)
def test_input_it_cannot_price_is_none_never_zero(s: float, k: float, t: float, iv: float, right: str) -> None:
    assert bs.price(s, k, t, iv, right, r=R, q=Q) is None
    assert bs.greeks(s, k, t, iv, right, r=R, q=Q) is None
    assert bs.vanna_charm(s, k, t, iv, right, r=R, q=Q) is None
    if iv > 0:  # implied_vol takes no vol
        assert bs.implied_vol(1.0, s, k, t, right, r=R, q=Q) is None


def test_implied_vol_refuses_a_mark_it_cannot_solve() -> None:
    assert bs.implied_vol(0.0, 100.0, 100.0, 0.1, "C", r=R, q=Q) is None
    assert bs.implied_vol(-1.0, 100.0, 100.0, 0.1, "C", r=R, q=Q) is None
    mark = bs.price(100.0, 100.0, 0.1, 0.25, "C", r=R, q=Q)
    assert mark is not None
    assert bs.implied_vol(mark, 100.0, 100.0, 0.1, "C", r=R, q=Q, hi=0.1) is None  # outside the bracket
    one_step = bs.implied_vol(mark, 100.0, 100.0, 0.1, "C", r=R, q=Q, max_iter=1)
    assert one_step is not None  # out of iterations: the bracket's midpoint, the best it has
    assert bs.IV_LO <= one_step <= bs.IV_HI
    for lo, hi in ((0.0, 1.0), (0.5, 0.5), (-1.0, 2.0)):
        with pytest.raises(ValueError, match="bracket"):
            bs.implied_vol(mark, 100.0, 100.0, 0.1, "C", r=R, q=Q, lo=lo, hi=hi)


def test_a_deep_out_of_the_money_mark_falls_back_to_bisection() -> None:
    s, k, t, iv = 100.0, 300.0, 0.05, 1.9  # Newton's at-the-money seed has ~no vega here
    mark = bs.price(s, k, t, iv, "C", r=R, q=Q)
    assert mark is not None
    assert bs.implied_vol(mark, s, k, t, "C", r=R, q=Q) == pytest.approx(iv, abs=1e-3)


def test_newton_converging_outside_the_bracket_is_none() -> None:
    mark = bs.price(100.0, 100.0, 0.1, 0.2, "C", r=R, q=Q)
    assert mark is not None
    assert bs.implied_vol(mark, 100.0, 100.0, 0.1, "C", r=R, q=Q, lo=0.3) is None
