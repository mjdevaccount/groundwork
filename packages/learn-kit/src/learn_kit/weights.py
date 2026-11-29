"""Earned weights: a measured edge becomes a weight only through a trust gate, shrinkage and smoothing.

Three guards, so that noise never becomes conviction:

1. The trust gate: an input the caller's own gate has not trusted gets a target weight of 0, so
   its weight decays toward 0 rather than growing.
2. Empirical-Bayes shrinkage toward 0, `value * n / (n + k0)`: a small sample pulls the measured
   edge toward nothing even after the gate opens (half-shrunk at `n = k0`). Pass the EFFECTIVE
   sample size (overlap-deflated), not a raw count: overlapping outcome windows overstate the
   independent information, and a raw count barely shrinks.
3. Exponential smoothing, `w_new = (1 - alpha) * w_prior + alpha * target`: the weight drifts toward
   its target instead of jumping, so one good stretch cannot dominate. The blend runs on the SIGNED
   weight, so a sign reversal decays the old direction before it grows the new one.

`tilt` combines earned weights into one vote, clamped, so a broad consensus moves a score by at most
the cap however many inputs earn in.

Checked first: scikit-learn's shrinkage estimators (`LedoitWolf`, `ShrunkCovariance`) shrink a
covariance matrix, and River's `EWMean` smooths a stream's mean; neither carries the gate, the
signed blend or the clamp, and both are fitting libraries the core does not load. The arithmetic is
a few lines of the standard library.

Invariants:
    - Pure: no clock, no I/O; standard library only.
    - An untrusted input never gains weight: its target is 0.
    - A missing or non-finite measured value is unknown (`shrink` returns None), never 0.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Earned:
    """One input's new weight, with what it was derived from.

    Attributes:
        weight: The magnitude, 0.0 or more (0.0 once it has decayed below the floor).
        direction: The sign the weight votes with: 1, -1, or 0 when the weight is 0.
        target: The clamped, shrunk value the smoothing moved toward (0.0 when untrusted or unknown).
        shrunk: The shrunk measured value; None when the measured value was unknown.
        trusted: Whether the caller's gate trusted the input.
    """

    weight: float
    direction: int
    target: float
    shrunk: float | None
    trusted: bool


def _finite(name: str, value: float) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value}")
    return number


def shrink(value: float | None, n: float, k0: float) -> float | None:
    """Return `value * n / (n + k0)`, the measured value shrunk toward 0 by its sample size.

    Args:
        value: The measured value (an information coefficient, an edge).
        n: The effective sample size; at or below 0 there is no evidence, and the value shrinks
            all the way to 0.0. A sample size that is not finite is unknown.
        k0: The prior's strength, 0 or more: the sample size at which the value is half-shrunk.

    Returns:
        The shrunk value, or None when `value` is None, or it or `n` is not finite (unknown, not 0).

    Raises:
        ValueError: `k0` negative or not finite.
    """
    strength = _finite("k0", k0)
    if strength < 0.0:
        raise ValueError(f"k0 must be >= 0, got {k0}")
    if value is None or not (math.isfinite(value) and math.isfinite(n)):
        return None
    size = float(n)
    if size <= 0.0:
        return 0.0
    return value * size / (size + strength)


def earn(
    value: float | None,
    n: float,
    *,
    trusted: bool,
    prior: float,
    alpha: float,
    w_max: float,
    k0: float,
    floor: float = 0.0,
) -> Earned:
    """Return one input's new weight: gated, shrunk, clamped to `[-w_max, w_max]`, then smoothed.

    Args:
        value: The measured value; None or non-finite is unknown (target 0, the weight decays).
        n: The effective sample size the shrinkage reads; not finite is unknown (target 0).
        trusted: Whether the caller's gate trusted the input; untrusted means target 0.
        prior: The SIGNED prior weight (magnitude times direction from the last run).
        alpha: The smoothing rate, in [0, 1] (1 jumps straight to the target).
        w_max: The largest magnitude a target may have, more than 0.
        k0: The shrinkage prior's strength (`shrink`).
        floor: A blended magnitude below this is 0.0 (direction 0); the default keeps any non-zero.

    Returns:
        The new weight. The direction carries the blended sign even while the weight decays, so
        the signed prior stays continuous across a stretch of no trust.

    Raises:
        ValueError: `alpha` outside [0, 1], `w_max` not positive, `floor` negative, or `prior`
            or `k0` not finite (`shrink`).
    """
    rate, cap, start, least = (
        _finite(k, v) for k, v in (("alpha", alpha), ("w_max", w_max), ("prior", prior), ("floor", floor))
    )
    if not 0.0 <= rate <= 1.0:
        raise ValueError(f"alpha must be in [0, 1], got {alpha}")
    if cap <= 0.0:
        raise ValueError(f"w_max must be > 0, got {w_max}")
    if least < 0.0:
        raise ValueError(f"floor must be >= 0, got {floor}")
    shrunk = shrink(value, n, k0)
    target = max(-cap, min(cap, shrunk)) if trusted and shrunk is not None else 0.0
    signed = (1.0 - rate) * start + rate * target
    weight = abs(signed)
    if weight < least or weight == 0.0:
        return Earned(0.0, 0, target, shrunk, trusted)
    return Earned(weight, 1 if signed > 0 else -1, target, shrunk, trusted)


def tilt(weights: Mapping[str, tuple[float, int]], values: Mapping[str, float | None], *, cap: float = 1.0) -> float:
    """Return the net vote of the earned weights on the current readings, clamped to `[-cap, cap]`.

    Each input votes `weight * direction * sign(reading)`: whether its reading now agrees with the
    direction it earned. An input with no reading (absent, None or not finite), or whose weight or
    direction is not finite, does not vote: an unknown weight is no vote, never the cap.
    Opposite votes that each overflow to infinity cancel to 0.0, not the cap.

    Args:
        weights: Input name to `(weight, direction)`.
        values: Input name to its current reading.
        cap: The largest magnitude the vote may reach, more than 0.

    Returns:
        The clamped vote; 0.0 when nothing votes.

    Raises:
        ValueError: `cap` not positive and finite.
    """
    bound = _finite("cap", cap)
    if bound <= 0.0:
        raise ValueError(f"cap must be > 0, got {cap}")
    total = 0.0
    for name, (weight, direction) in weights.items():
        reading = values.get(name)
        if reading is None or not (math.isfinite(reading) and math.isfinite(weight) and math.isfinite(direction)):
            continue
        if reading == 0:
            continue
        total += float(weight) * float(direction) * (1.0 if reading > 0 else -1.0)
    if math.isnan(total):  # opposite votes that each overflowed: no net direction, so no vote
        return 0.0
    return max(-bound, min(bound, total))


__all__ = ["Earned", "earn", "shrink", "tilt"]
