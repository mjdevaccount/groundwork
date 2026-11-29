"""forecast._types: what counts as a finite number and as a probability."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import numpy as np

from honesty_stats.forecast import finite_real, valid_p


def test_finite_real() -> None:
    assert finite_real(1) and finite_real(0.5) and finite_real(Fraction(1, 3)) and finite_real(np.float64(2.0))
    assert not finite_real(True)  # a bool is not a number here
    assert not finite_real("1") and not finite_real(Decimal("0.5")) and not finite_real(None)
    assert not finite_real(float("inf")) and not finite_real(float("nan"))
    assert not finite_real(10**400)  # past float range: OverflowError inside, False outside


def test_valid_p() -> None:
    assert valid_p(0) and valid_p(1.0) and valid_p(Fraction(1, 2)) and valid_p(np.float32(0.25))
    assert not valid_p(True) and not valid_p(-0.01) and not valid_p(1.01) and not valid_p(float("nan"))
