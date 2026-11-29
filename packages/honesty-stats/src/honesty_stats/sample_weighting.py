"""Sample-uniqueness weights for OVERLAPPING labels (Lopez de Prado, AFML ch. 4, Snippets 4.1/4.2/4.4).

Labels whose spans overlap are not independent draws: a thousand rows whose forward windows share
most of their minutes carry far fewer than a thousand observations' worth of information, and the
raw count inflates every t-statistic and collapses every interval built on it. This module deflates
the count to an EFFECTIVE sample size by average uniqueness, and gives the uniqueness-weighted rate
and Brier score a per-group calibration consumes.

Checked against the MIT reference `jjakimoto/finance_ml` (sampling/co_events.py, weight.py) and the
book; no library on numpy/scipy implements average uniqueness. Two invariants the reference holds
and this module mirrors:

- `u_i = mean_{t in [t0, t1]}(1 / c_t)` is the arithmetic mean of the RECIPROCALS, not
  `1 / mean(c_t)` and not a covered-point ratio. It is computed by exact segment integration.
- a label's span ends at its FIRST barrier touch `t1` (a right-censored label ends at the vertical
  barrier); the caller resolves `t1`, and an open `t1` must be filled before spans arrive here.

The sequential bootstrap (AFML 4.5/4.6) is out of scope: it draws training samples for a bagged
classifier; a per-group rate or Brier score needs the weights `u_i`, not a resample.

Time is an integer ordinal on ONE shared timeline (for example epoch minutes), so concurrency counts
genuine overlap across groups. Spans are inclusive: `(t0, t1)` covers `t0, t0 + 1, ..., t1`.

Invariants:
    - Importing this module loads the standard library only (`weighted_brier` imports `basic`,
      and with it scipy, when called).
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Hashable, Sequence

#: An inclusive `(t0, t1)` span on an integer timeline.
Span = tuple[int, int]


def _concurrency_segments(spans: Sequence[Span]) -> tuple[list[int], list[int]]:
    """Return the piecewise-constant concurrency `c_t = sum_i 1{t0_i <= t <= t1_i}`.

    `c_seg[k]` is the concurrency on the half-open interval `[pts[k], pts[k + 1])`: a difference
    array over the start and end + 1 breakpoints, prefix-summed, O(M log M).
    """
    delta: dict[int, int] = defaultdict(int)
    for a, b in spans:
        delta[a] += 1
        delta[b + 1] -= 1
    pts = sorted(delta)
    c_seg: list[int] = []
    run = 0
    for k in range(len(pts) - 1):
        run += delta[pts[k]]
        c_seg.append(run)
    return pts, c_seg


def avg_uniqueness(spans: Sequence[Span]) -> list[float]:
    """Return each label's average uniqueness `u_i` in (0, 1], aligned to `spans`.

    `u_i = (sum_{t in [t0_i, t1_i]} 1 / c_t) / (t1_i - t0_i + 1)`, integrated exactly over the
    piecewise-constant concurrency. Inside a label's own span `c_t >= 1` (the label covers itself),
    so `1 / c_t` is finite; a segment an empty span drove to zero or below contributes nothing.

    Args:
        spans: One inclusive `(t0, t1)` span per label, on a shared integer timeline.

    Returns:
        One weight per span; 0.0 for an empty span (`t1 < t0`).
    """
    if not spans:
        return []
    pts, c_seg = _concurrency_segments(spans)
    out: list[float] = []
    for a, b in spans:
        n_pts = b - a + 1
        if n_pts <= 0:
            out.append(0.0)
            continue
        total = 0.0
        lo = bisect.bisect_right(pts, a) - 1  # the first elementary interval starting at or before a
        for k in range(lo, len(pts) - 1):
            seg_lo, seg_hi = pts[k], pts[k + 1] - 1  # inclusive points of segment k
            if seg_lo > b:
                break
            ov_lo = max(seg_lo, a)
            ov_hi = min(seg_hi, b)
            c = c_seg[k]
            # c <= 0 only where an EMPTY span (t1 < t0) left a negative step beside this one
            if ov_hi < ov_lo or c <= 0:
                continue
            total += (ov_hi - ov_lo + 1) * (1.0 / c)
        out.append(total / n_pts)
    return out


def spans_from_timestamps(ts: Sequence[int], *, horizon: int) -> list[Span]:
    """Return the label spans of observations that share ONE forward horizon: `(t, t + horizon)`.

    Where a label's true end is known per row (a first-touch barrier), build the spans from that
    instead: a fixed horizon assumes the vertical barrier every time, which slightly OVERSTATES the
    overlap and so understates the effective count (the conservative direction).

    Args:
        ts: Each observation's integer timestamp on the shared timeline.
        horizon: The forward window, in the timeline's units; a negative value counts as 0.

    Returns:
        One inclusive span per timestamp.
    """
    h = max(0, int(horizon))
    return [(int(t), int(t) + h) for t in ts]


def effective_n_from_timestamps(ts: Sequence[int], *, horizon: int) -> float:
    """Return the overlap-deflated sample size of observations sharing one forward horizon.

    The number that belongs next to a statistic computed over overlapping labels; see
    `spans_from_timestamps` for the span each timestamp gets.

    Args:
        ts: Each observation's integer timestamp on the shared timeline.
        horizon: The forward window, in the timeline's units.

    Returns:
        `sum_i u_i`; 0.0 for no observations.
    """
    if not ts:
        return 0.0
    return effective_n(avg_uniqueness(spans_from_timestamps(ts, horizon=horizon)))


def effective_n(weights: Sequence[float]) -> float:
    """Return `sum_i u_i`, the overlap-deflated sample size; it replaces the raw count downstream.

    Args:
        weights: The labels' average uniqueness (`avg_uniqueness`).

    Returns:
        The sum of the weights.
    """
    return float(sum(weights))


def uniqueness_by_group(keys: Sequence[Hashable | None]) -> list[float]:
    """Return `1 / (observations sharing this key)` per observation: a group-concurrency proxy.

    Observations in a dense group are down-weighted so every group contributes about equally to a
    weighted estimate. A None key is an observation with no group and keeps full weight 1.0.

    Args:
        keys: Each observation's group key, or None.

    Returns:
        One weight per key, aligned to `keys`.
    """
    counts: dict[Hashable, int] = {}
    for k in keys:
        if k is not None:
            counts[k] = counts.get(k, 0) + 1
    return [1.0 / counts[k] if k is not None else 1.0 for k in keys]


def weighted_rate(weights: Sequence[float], y: Sequence[int]) -> float | None:
    """Return the uniqueness-weighted outcome rate `sum_i u_i y_i / sum_i u_i`.

    Args:
        weights: One weight per outcome.
        y: The 0/1 outcomes.

    Returns:
        The weighted rate, or None when the weights sum to zero or less.

    Raises:
        ValueError: `weights` and `y` differ in length.
    """
    sw = sum(weights)
    if sw <= 0:
        return None
    return sum(w * yi for w, yi in zip(weights, y, strict=True)) / sw


def weighted_brier(weights: Sequence[float], p: Sequence[float], y: Sequence[int]) -> float | None:
    """Return the uniqueness-weighted Brier score `sum_i u_i (p_i - y_i)^2 / sum_i u_i`.

    A weighted MEAN: the denominator is the sum of the weights, not the effective count (they
    coincide only while the weights ARE the uniqueness, and a later rescale must not break the
    score). `basic.brier` with `weights`.

    Args:
        weights: One weight per forecast.
        p: The forecast probabilities.
        y: The 0/1 outcomes.

    Returns:
        The weighted Brier score; None as `basic.brier` returns it (no rows, zero total weight).
    """
    from honesty_stats import basic

    return basic.brier(p, y, weights)


__all__ = [
    "Span",
    "avg_uniqueness",
    "effective_n",
    "effective_n_from_timestamps",
    "spans_from_timestamps",
    "uniqueness_by_group",
    "weighted_brier",
    "weighted_rate",
]
