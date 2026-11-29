"""Excursion labels over a high/low path after a signal, stdlib only.

Three small pieces that sit beside the full `forward.label` walk, for a caller that holds only the
`(ts, high, low)` path after a signal and its reference price:

- `first_touch`: the minute the RUNNING favourable or adverse excursion first reaches its barrier
  (a triple-barrier event's resolution time; never touching is right-censored by the caller);
- `signal_excursions`: the maximum favourable and adverse excursion from the reference, and the
  minutes to the first favourable move;
- `barrier_outcome`: +1 / -1 / 0 from two window-aggregate excursions, and None when both
  barriers were reached (the order inside a window is unknowable from aggregates).

`side` is +1 when an UP move is favourable and -1 when a DOWN move is; anything else is refused.
Excursions are positive magnitudes in percent of the reference. Unknown is None, never 0.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["Excursions", "PathBar", "barrier_outcome", "first_touch", "signal_excursions"]

#: One step of a path: `(ts, high, low)`; a missing high or low is None.
PathBar = tuple[dt.datetime, float | None, float | None]


def _check_side(side: int) -> None:
    if side not in (1, -1):
        raise ValueError(f"side is +1 (up favourable) or -1 (down favourable), not {side!r}")


def first_touch(
    ref: float, side: int, path: Sequence[PathBar], *, favorable_pct: float, adverse_pct: float
) -> int | None:
    """Return the minutes to the first bar at which a running excursion reaches its barrier.

    The running maximum up- and down-excursions (% of `ref`) are updated bar by bar; the label
    resolves at the FIRST bar where the favourable one reaches `favorable_pct` OR the adverse one
    reaches `adverse_pct`. Which barrier won is not reported: this is the span end only.

    Args:
        ref: The reference price (the event's spot).
        side: +1 when up is favourable, -1 when down is.
        path: The forward `(ts, high, low)` bars, ts-sorted; high and low must be present.
        favorable_pct: The favourable barrier, % of `ref`.
        adverse_pct: The adverse barrier, % of `ref`.

    Returns:
        Minutes from the first path bar's start to the touching bar's end (at least 1), or None
        when no barrier resolves on the path or `ref` is not positive.
    """
    _check_side(side)
    if ref <= 0 or not path:
        return None
    base = path[0][0]
    run_up = run_dn = 0.0
    for ts, hi, lo in path:
        if hi is None or lo is None:
            continue
        run_up = max(run_up, (hi - ref) / ref * 100.0)
        run_dn = max(run_dn, (ref - lo) / ref * 100.0)
        favorable, adverse = (run_up, run_dn) if side > 0 else (run_dn, run_up)
        if favorable >= favorable_pct or adverse >= adverse_pct:
            return max(1, round((ts - base).total_seconds() / 60.0) + 1)
    return None


@dataclass(frozen=True)
class Excursions:
    """Signal-anchored excursions, unrounded.

    Attributes:
        mfe_pct: The maximum favourable excursion, % of the reference (a positive magnitude).
        mae_pct: The maximum adverse excursion, % of the reference (a positive magnitude).
        time_to_favorable_min: Minutes from the first path bar to the first favourable move past
            the epsilon; None when it never went favourable.
    """

    mfe_pct: float | None
    mae_pct: float | None
    time_to_favorable_min: float | None


_UNKNOWN = Excursions(None, None, None)


def signal_excursions(
    ref: float | None, path: Sequence[PathBar], side: int, *, favorable_eps_pct: float = 0.0
) -> Excursions:
    """Return the favourable and adverse excursions of a path relative to a signal's reference price.

    Args:
        ref: The reference price at the signal.
        path: The `(ts, high, low)` bars AFTER the signal, ts-sorted; a missing high or low skips
            that side for that bar.
        side: +1 when up is favourable, -1 when down is.
        favorable_eps_pct: A favourable move counts for `time_to_favorable_min` only once it
            exceeds this.

    Returns:
        The excursions; all None when `ref` is missing or not positive, or the path is empty.
    """
    _check_side(side)
    if ref is None or ref <= 0 or not path:
        return _UNKNOWN
    up = dn = 0.0
    ttf: float | None = None
    base = path[0][0]
    for ts, hi, lo in path:
        if hi is not None:
            up = max(up, (hi - ref) / ref * 100.0)
        if lo is not None:
            dn = max(dn, (ref - lo) / ref * 100.0)
        fav = up if side > 0 else dn
        if ttf is None and fav > favorable_eps_pct:
            ttf = max(0.0, (ts - base).total_seconds() / 60.0)
    mfe, mae = (up, dn) if side > 0 else (dn, up)
    return Excursions(mfe, mae, ttf)


def barrier_outcome(mfe_pct: float | None, mae_pct: float | None, *, tp_pct: float, sl_pct: float) -> int | None:
    """Return the triple-barrier outcome from window-aggregate excursions.

    Args:
        mfe_pct: The maximum favourable excursion %.
        mae_pct: The maximum adverse excursion %.
        tp_pct: The take-profit barrier %, positive.
        sl_pct: The stop barrier %, positive.

    Returns:
        +1 the take-profit barrier was reached, -1 the stop was, 0 neither (right-censored, kept).
        None when both were reached (the order inside the window is unknowable, and a magnitude
        tie-break would bias the label), an excursion is missing, or a barrier is not positive.
    """
    if mfe_pct is None or mae_pct is None or tp_pct <= 0 or sl_pct <= 0:
        return None
    hit_tp = mfe_pct >= tp_pct
    hit_sl = mae_pct >= sl_pct
    if hit_tp and hit_sl:
        return None
    if hit_tp:
        return 1
    return -1 if hit_sl else 0
