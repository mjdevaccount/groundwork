"""Session VWAP: one definition, stdlib only.

Typical price `(high + low + close) / 3` weighted by volume, over the bars that REPORTED a volume.
A bar missing any of high, low, close or volume is weightless AND uncounted: a missing volume means
"not measured" (some feeds write it on purpose for quote-sampled bars), never zero. A genuine
0-volume bar is counted but adds no weight. With no volume-bearing bar the VWAP is None: withheld,
never invented (summing closes over a session with no volume reads as a price of 0).
`vwap_sigma_series` is the dispersion around it: the running volume-weighted standard deviation of
the typical price about a running VWAP the caller passes (the unit of a VWAP +/- k sigma band).

Library checked: pandas-ta and TA-Lib compute VWAP over numpy/pandas frames, which this package's
core may not import; neither withholds on missing volume.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = ["session_vwap", "typical_volume", "vwap_series", "vwap_sigma_series"]


def typical_volume(bar: Mapping[str, Any]) -> tuple[float, float] | None:
    """Return `(typical price, volume)` for one bar, or None when high, low, close or volume is missing."""
    h, lo, c, v = bar.get("high"), bar.get("low"), bar.get("close"), bar.get("volume")
    if h is None or lo is None or c is None or v is None:
        return None
    return (float(h) + float(lo) + float(c)) / 3.0, float(v)


def vwap_series(bars: Iterable[Mapping[str, Any]]) -> list[float | None]:
    """Return the running VWAP per bar, point-in-time: entry i uses only `bars[: i + 1]`.

    Each entry is None until the first bar with a positive volume.
    """
    out: list[float | None] = []
    num = den = 0.0
    for b in bars:
        tv = typical_volume(b)
        if tv is not None:
            num += tv[0] * tv[1]
            den += tv[1]
        out.append(num / den if den > 0 else None)
    return out


def session_vwap(bars: Iterable[Mapping[str, Any]] | None) -> tuple[float | None, int]:
    """Return `(VWAP over bars, number of bars that reported a volume)`.

    The count rides along so a partial-coverage session is reported with its base, not silently
    averaged. None (or no volume-bearing bar) gives `(None, n)`.
    """
    num = den = 0.0
    n_used = 0
    for b in bars or []:
        tv = typical_volume(b)
        if tv is None:
            continue
        n_used += 1
        num += tv[0] * tv[1]
        den += tv[1]
    return (num / den if den > 0 else None), n_used


def vwap_sigma_series(bars: Iterable[Mapping[str, Any]], vwaps: Sequence[float | None]) -> list[float | None]:
    """Return the running volume-weighted standard deviation of the typical price about the VWAP.

    Entry i is `sqrt(max(0, sum(t^2 * v) / sum(v) - vwaps[i]^2))` over the volume-bearing bars of
    `bars[: i + 1]` (point-in-time), with `t, v` from `typical_volume`. The mean is the caller's
    running VWAP (normally `vwap_series(bars)`), so the two series stay one definition. A negative
    variance from floating-point cancellation is clamped to 0.

    Args:
        bars: the session's bars, in order.
        vwaps: the running VWAP per bar; an entry past its end reads as None.

    Returns:
        One entry per bar: None until a positive volume has been seen, or where `vwaps[i]` is None.
    """
    out: list[float | None] = []
    den = s_tv2 = 0.0
    for i, b in enumerate(bars):
        tv = typical_volume(b)
        if tv is not None:
            t, v = tv
            den += v
            s_tv2 += t * t * v
        w = vwaps[i] if i < len(vwaps) else None
        if den > 0 and w is not None:
            out.append(math.sqrt(max(0.0, s_tv2 / den - w * w)))
        else:
            out.append(None)
    return out
