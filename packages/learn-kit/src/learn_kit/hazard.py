"""A discrete-time hazard: P(the event in the next time bucket | no event yet), from censored spells.

Each spell is a right-censored observation: how long it ran, whether the event ended it (else it
was censored at that time, never dropped), and an optional group. Time is cut into `n_buckets`
equal buckets over `[0, t_max]`. A spell ending in bucket k is at risk in buckets 0..k and, if the
event ended it, an event in bucket k (the actuarial convention: a spell censored in a bucket counts
fully at risk there).

The fit is the pooled discrete-time hazard (the person-period logistic with one dummy per bucket;
Singer and Willett 2003). Its saturated maximum-likelihood rate per bucket is the life-table
`events / at_risk`; each is ridge-stabilised in closed form by its conjugate Beta prior centred on
the pooled rate `H = sum(events) / sum(at_risk)`, so `h_b = (e_b + ridge * H) / (r_b + ridge)`: a
bucket with little mass collapses to `H` instead of inventing a spike. A group gets its own curve
only when it carries `min_group_n` spells and `min_group_events` events; its buckets shrink toward
the group's own rate, itself shrunk toward `H`. Below `min_n` spells or `min_events` events there
is no shape to claim, and the fit is `flat` at `H`.

`hazard`, `survival` and `first_crossing` read a fit; a group without its own curve reads the
pooled one. Harrell's concordance of a fit over held-out spells is the `[sksurv]` adapter's
(`learn_kit.adapters.sksurv.concordance`).

Checked before writing: lifelines (Kaplan-Meier, Nelson-Aalen, Cox, the parametric and piecewise
fitters) and statsmodels (`PHReg`, `SurvfuncRight`) fit continuous-time or proportional-hazards
models; neither fits a Beta-ridged discrete-time curve with evidence floors per group.

Invariants:
    - Pure and deterministic: no clock, no I/O, the standard library only.
    - No spells, or a duration that is negative or not finite, fits nothing (None), never a curve.
    - Every hazard is in [0, 1] (a curve bucket below 1); survival is non-increasing in time.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

#: How a fit's curve was reached.
Method = Literal["curve", "flat"]

#: The ceiling on a bucket's hazard, so survival through it is never exactly 0.
_H_MAX = 0.999999


@dataclass(frozen=True)
class Spell:
    """One right-censored observation.

    Attributes:
        duration: Elapsed time to the event or the censor (any unit, at least 0).
        event: The event ended the spell; False means it was censored at `duration`.
        group: The conditioning group, or None.
    """

    duration: float
    event: bool
    group: str | None = None


@dataclass(frozen=True)
class GroupCurve:
    """One group's own hazard curve.

    Attributes:
        hazards: The per-bucket hazards.
        n: The group's spells.
        n_events: The group's events.
    """

    hazards: tuple[float, ...]
    n: int
    n_events: int


@dataclass(frozen=True)
class HazardFit:
    """A fitted discrete-time hazard.

    Attributes:
        method: `curve` (per-bucket hazards) or `flat` (too little evidence: every bucket is `pooled`).
        n_buckets: The number of buckets.
        t_max: The right edge of the last bucket.
        bucket_width: `t_max / n_buckets`.
        n: The spells.
        n_events: The events.
        censored_frac: The share of spells censored.
        pooled: H, the pooled per-bucket rate.
        hazards: The per-bucket hazards (`n_buckets` of them).
        groups: Each group with its own curve; a group not here reads `hazards`.
    """

    method: Method
    n_buckets: int
    t_max: float
    bucket_width: float
    n: int
    n_events: int
    censored_frac: float
    pooled: float
    hazards: tuple[float, ...]
    groups: Mapping[str, GroupCurve] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "groups", MappingProxyType(dict(self.groups)))


def bucket(t: float, bucket_width: float, n_buckets: int) -> int:
    """Return the bucket of elapsed time `t`: bucket b covers `[b * w, (b + 1) * w)`.

    Args:
        t: The elapsed time.
        bucket_width: The bucket width w.
        n_buckets: The number of buckets; a time at or past the last edge (infinity included) is in
            the last one.

    Returns:
        The bucket index in `[0, n_buckets - 1]`; 0 for a negative time, a width at or below 0, or
        a single bucket.

    Raises:
        ValueError: `t` is NaN (it is in no bucket).
    """
    if math.isnan(t):
        raise ValueError("an elapsed time of NaN is in no bucket")
    if bucket_width <= 0 or n_buckets <= 1 or t <= 0:
        return 0
    if t >= bucket_width * n_buckets:
        return n_buckets - 1
    return min(int(t // bucket_width), n_buckets - 1)


def _curve(
    rows: Iterable[tuple[float, bool]], width: float, n_buckets: int, ridge: float, anchor: float | None
) -> tuple[tuple[float, ...], float, int, int]:
    at_risk = [0] * n_buckets
    events = [0] * n_buckets
    n = 0
    for duration, event in rows:
        n += 1
        k = bucket(duration, width, n_buckets)
        for b in range(k + 1):
            at_risk[b] += 1
        if event:
            events[k] += 1
    total_risk, total_events = sum(at_risk), sum(events)
    pooled = total_events / total_risk if total_risk > 0 else 0.0
    centre = pooled if anchor is None else anchor
    hazards = tuple(
        min(_H_MAX, max(0.0, (events[b] + ridge * centre) / (at_risk[b] + ridge) if at_risk[b] + ridge > 0 else centre))
        for b in range(n_buckets)
    )
    return hazards, pooled, n, total_events


def fit(
    spells: Iterable[Spell],
    n_buckets: int = 8,
    *,
    t_max: float | None = None,
    ridge: float = 6.0,
    min_n: int = 40,
    min_events: int = 8,
    min_group_n: int = 30,
    min_group_events: int = 6,
) -> HazardFit | None:
    """Fit the pooled discrete-time hazard over right-censored spells.

    Args:
        spells: The observations.
        n_buckets: The number of equal time buckets, a whole number (at least 1).
        t_max: The right edge of the last bucket; by default the longest duration, or 1 when every
            duration is 0.
        ridge: The Beta pseudo-count each bucket is shrunk toward its anchor with (at least 0):
            larger is flatter.
        min_n: Fewer spells than this fit `flat`.
        min_events: Fewer events than this fit `flat`.
        min_group_n: A group with fewer spells reads the pooled curve.
        min_group_events: A group with fewer events reads the pooled curve.

    Returns:
        The fit, or None when there are no spells or a duration is negative or not finite.

    Raises:
        ValueError: `n_buckets` is not a whole number >= 1, `ridge` is negative or not finite, or
            `t_max` is given and not finite and > 0.
    """
    if isinstance(n_buckets, bool) or not isinstance(n_buckets, int) or n_buckets < 1:
        raise ValueError(f"n_buckets must be a whole number >= 1, got {n_buckets!r}")
    if not (math.isfinite(ridge) and ridge >= 0.0):
        raise ValueError(f"ridge must be finite and >= 0, got {ridge}")
    if t_max is not None and not (math.isfinite(t_max) and t_max > 0.0):
        raise ValueError(f"t_max must be finite and > 0, got {t_max}")
    rows = [(float(s.duration), bool(s.event), s.group) for s in spells]
    if not rows or any(not (math.isfinite(d) and d >= 0.0) for d, _e, _g in rows):
        return None
    nb = n_buckets
    n = len(rows)
    n_events = sum(1 for _d, e, _g in rows if e)
    edge = t_max if t_max is not None else max(d for d, _e, _g in rows)
    edge = edge if edge > 0.0 else 1.0
    width = edge / nb
    hazards, pooled, _n, _ne = _curve(((d, e) for d, e, _g in rows), width, nb, ridge, None)
    censored_frac = (n - n_events) / n
    if n < min_n or n_events < min_events:
        return HazardFit("flat", nb, edge, width, n, n_events, censored_frac, pooled, (pooled,) * nb)
    by_group: dict[str, list[tuple[float, bool]]] = {}
    for d, e, g in rows:
        if g is not None:
            by_group.setdefault(g, []).append((d, e))
    groups: dict[str, GroupCurve] = {}
    for g, grows in by_group.items():
        g_events = sum(1 for _d, e in grows if e)
        if len(grows) < min_group_n or g_events < min_group_events:
            continue
        g_risk = sum(1 + bucket(d, width, nb) for d, _e in grows)
        g_rate = (g_events + ridge * pooled) / (g_risk + ridge) if g_risk + ridge > 0 else pooled
        g_hazards, _gp, g_n, g_ne = _curve(grows, width, nb, ridge, g_rate)
        groups[g] = GroupCurve(g_hazards, g_n, g_ne)
    return HazardFit("curve", nb, edge, width, n, n_events, censored_frac, pooled, hazards, groups)


def curve(model: HazardFit, group: str | None = None) -> tuple[float, ...]:
    """Return the per-bucket hazards a group reads: its own curve, else the pooled one.

    Args:
        model: The fit.
        group: The group, or None for the pooled curve.

    Returns:
        The hazards, `model.n_buckets` of them.
    """
    own = model.groups.get(group) if group is not None else None
    return own.hazards if own is not None else model.hazards


def hazard(model: HazardFit, t: float, group: str | None = None) -> float:
    """Return P(the event in the bucket holding `t` | no event before it).

    Args:
        model: The fit.
        t: The elapsed time.
        group: The group, or None for the pooled curve.

    Returns:
        The bucket's hazard.

    Raises:
        ValueError: `t` is NaN.
    """
    return curve(model, group)[bucket(t, model.bucket_width, model.n_buckets)]


def survival(model: HazardFit, t: float, group: str | None = None) -> float:
    """Return S(t): P(no event through the bucket holding `t`), the product of `1 - h_b` up to it.

    Args:
        model: The fit.
        t: The elapsed time.
        group: The group, or None for the pooled curve.

    Returns:
        S(t) in [0, 1], non-increasing in `t`.

    Raises:
        ValueError: `t` is NaN.
    """
    s = 1.0
    for h in curve(model, group)[: bucket(t, model.bucket_width, model.n_buckets) + 1]:
        s *= 1.0 - h
    return s


def first_crossing(model: HazardFit, threshold: float, group: str | None = None) -> float | None:
    """Return the left edge of the first bucket whose hazard is at or above `threshold`.

    Args:
        model: The fit.
        threshold: The hazard bar.
        group: The group, or None for the pooled curve.

    Returns:
        The elapsed time the hazard first reaches the bar (0.0 for a flat fit already above it), or
        None when no bucket reaches it or the bar is not finite.
    """
    if not math.isfinite(threshold):
        return None
    for b, h in enumerate(curve(model, group)):
        if h >= threshold:
            return b * model.bucket_width
    return None


__all__ = [
    "GroupCurve",
    "HazardFit",
    "Method",
    "Spell",
    "bucket",
    "curve",
    "first_crossing",
    "fit",
    "hazard",
    "survival",
]
