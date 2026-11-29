"""What counts as a number and as a probability here."""

from __future__ import annotations

import math
import numbers


def finite_real(v: object) -> bool:
    """Return True for a finite `numbers.Real` that is not a bool (a weight, a strength). Never raises."""
    if isinstance(v, bool) or not isinstance(v, numbers.Real):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:  # an int or Fraction past float range is not a usable number here
        return False


def valid_p(p: object) -> bool:
    """Return True when `p` is a finite real probability in [0, 1] (a bool is not a probability).

    Any `numbers.Real` counts (`int`, `float`, numpy floating scalars, `Fraction`); `Decimal` is not
    a `numbers.Real` and is refused. A caller that accepts `p` reads it through `float`. Never raises.
    """
    return finite_real(p) and 0.0 <= float(p) <= 1.0  # type: ignore[arg-type]  # finite_real proved it Real


__all__ = ["finite_real", "valid_p"]
