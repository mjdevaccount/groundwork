"""The forward-outcome labeller: one walk from an event to what price did after it, stdlib only.

`label(events, bars, horizons, barriers=None, settle=SettlePolicy(), now=...)` returns, per event,
the return at each horizon, the maximum favourable and adverse excursion over the window, the first
barrier hit and how long it took, and a `Status` in {ok, no_data, pending}.

Every convention a hand-written outcome walk tends to pick silently is a `SettlePolicy` field
instead: the window edges (`(t0, t0+h]` or `[t0, t0+h)`), where the horizon's mark comes from, when
an event is matured, when missing data becomes `no_data`, what a bar touching both barriers means,
and whether a barrier touch may decide the label before the window is over. A consumer that moves
an existing walk onto this one writes that walk's conventions down as a named policy, so the move
changes no number.

Bar convention: `ts` is the bar's START (tz-aware), so a bar's close is known at `ts + settle.bar`.
Bars are mappings with `ts`, `open`, `high`, `low` and `close`, sorted by `ts`.

`now` is required and explicit: nothing here reads a clock. Unknown is None, never 0.
"""

from __future__ import annotations

import bisect
import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

__all__ = [
    "Bar",
    "BarrierFn",
    "Barriers",
    "Edges",
    "Entry",
    "Event",
    "Horizon",
    "Label",
    "SettlePolicy",
    "Span",
    "Status",
    "Tie",
    "label",
    "merge_spans",
    "tape_spans",
]

#: One bar: a mapping with `ts` (the bar's start, tz-aware), `open`, `high`, `low`, `close`.
Bar = Mapping[str, Any]
#: A duration, or a count of bars (for a daily series).
Horizon = dt.timedelta | int
#: A closed `[lo, hi]` time span.
Span = tuple[dt.datetime, dt.datetime]


class Entry(StrEnum):
    """Where the entry price comes from."""

    GIVEN = "given"  # the event carries its own entry price
    PRIOR_CLOSE = "prior_close"  # close of the last bar with ts <= t0
    NEXT_CLOSE = "next_close"  # close of the first in-window bar
    NEXT_OPEN = "next_open"  # open of the first in-window bar


class Edges(StrEnum):
    """Which bars a window holds, and the matching mark-buffer edge."""

    OPEN_CLOSED = "(t0, t0+h]"  # ts > t0 and ts <= t0+h; mark buffer [t0+h, t0+h+buf]
    CLOSED_OPEN = "[t0, t0+h)"  # ts >= t0 and ts < t0+h; mark buffer [t0+h, t0+h+buf)


class Tie(StrEnum):
    """What one bar that touches both barriers means."""

    ADVERSE = "adverse"  # the stop counts (conservative)
    AMBIGUOUS = "ambiguous"  # a bar has no internal order, so say so


class Status(StrEnum):
    """Whether a label is final."""

    OK = "ok"
    NO_DATA = "no_data"  # matured and stale, and the data is not there: it never will be
    PENDING = "pending"  # not matured, or matured but the data may still land


@dataclass(frozen=True)
class SettlePolicy:
    """Every convention of one outcome walk, named.

    Attributes:
        entry: Where the entry price comes from.
        edges: The window's edges.
        mark_buffer: The mark at horizon h is the first bar in the buffer opening AT `t0 + h`;
            None scans no buffer.
        mark_fallback: With an empty buffer, mark at the last in-window bar.
        settle_lag: Matured once `now >= t0 + max(horizon) + settle_lag` (bars land and get
            corrected late).
        stale_after: Missing data becomes `NO_DATA` once `now >= t0 + max(horizon) + stale_after`.
        tie: What a bar touching both barriers means.
        bar: One bar's length (a bar's close is known at `ts + bar`).
        session_bound: Restrict the window to bars on t0's own local session date, read in
            `session_tz`; the window never reaches the next day.
        session_tz: The zone a session date is read in. Required when `session_bound` is set.
        early_touch: A barrier touched before the window matures decides the label early; off,
            nothing is labelled before maturity.
        entry_within: `NEXT_*` entries only: the entry bar must start before `t0 + entry_within`
            (None = anywhere in the window). A late first bar is a different trade, not a delayed
            fill of this one.
    """

    entry: Entry = Entry.GIVEN
    edges: Edges = Edges.OPEN_CLOSED
    mark_buffer: dt.timedelta | None = dt.timedelta(minutes=10)
    mark_fallback: bool = True
    settle_lag: dt.timedelta = dt.timedelta(0)
    stale_after: dt.timedelta = dt.timedelta(0)
    tie: Tie = Tie.ADVERSE
    bar: dt.timedelta = dt.timedelta(minutes=1)
    session_bound: bool = False
    session_tz: dt.tzinfo | None = None
    early_touch: bool = False
    entry_within: dt.timedelta | None = None

    def __post_init__(self) -> None:
        if self.session_bound and self.session_tz is None:
            raise ValueError("session_bound needs session_tz: a session date has no zone by default")


@dataclass(frozen=True)
class Barriers:
    """Two barriers, side-relative.

    Attributes:
        target: The favourable barrier (None = none).
        stop: The adverse barrier (None = none).
        unit: `pct` compares the excursion % from entry (`(high - entry) / entry * 100 >= target`);
            `price` compares absolute levels.
    """

    target: float | None
    stop: float | None
    unit: str = "pct"


@dataclass(frozen=True)
class Event:
    """One event to label.

    Attributes:
        key: The caller's identifier, echoed on the label.
        symbol: The key into `label`'s bars mapping.
        t0: When the event happened (tz-aware).
        side: +1 long, -1 short, 0 undirected (excursions stay raw).
        entry: The entry price `Entry.GIVEN` reads.
        window: An excursion-window override (default: the longest horizon).
        barriers: Used when `label` gets no `BarrierFn`.
    """

    key: Any
    symbol: str
    t0: dt.datetime
    side: int = 0
    entry: float | None = None
    window: Horizon | None = None
    barriers: Barriers | None = None


@dataclass
class Label:
    """What price did after one event.

    Attributes:
        rets: Raw % return per horizon, not side-signed (`signed` signs it).
        marks: The price each return is from.
        mfe_pct: Side-aware favourable excursion % (the raw up-move when side == 0).
        mae_pct: Side-aware adverse excursion % (the raw down-move when side == 0).
        hit: `target`, `stop`, `timeout` or `ambiguous`; None when there are no barriers.
        ttb_bars: 1-based index of the deciding bar inside the window.
        ttb_min: Minutes from the first window bar's start to the deciding bar's end.
    """

    key: Any
    symbol: str
    t0: dt.datetime
    side: int
    status: Status
    entry: float | None = None
    rets: dict[Horizon, float | None] = field(default_factory=dict)
    marks: dict[Horizon, float | None] = field(default_factory=dict)
    max_high: float | None = None
    min_low: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    hit: str | None = None
    ttb_bars: int | None = None
    ttb_min: int | None = None
    window_bars: int = 0

    def signed(self, h: Horizon) -> float | None:
        """Return the horizon's return signed by the event's side (None when undirected or unknown)."""
        r = self.rets.get(h)
        return None if r is None or self.side == 0 else r * self.side


#: Barriers per event, given the resolved entry price.
BarrierFn = Callable[[Event, float], Barriers | None]


def _px(v: Any) -> float | None:
    return None if v is None else float(v)


def _pct(x: float, ref: float) -> float:
    return (x - ref) / ref * 100.0


def _window(bars: Sequence[Bar], ts: list[dt.datetime], ev: Event, h: Horizon, p: SettlePolicy) -> tuple[int, int]:
    """[i, j) indices of the bars inside the window under the policy's edges."""
    left = bisect.bisect_right if p.edges is Edges.OPEN_CLOSED else bisect.bisect_left
    i = left(ts, ev.t0)
    if isinstance(h, int):
        return i, min(i + h, len(bars))
    j = left(ts, ev.t0 + h)
    if p.session_bound:
        day = ev.t0.astimezone(p.session_tz).date()
        while j > i and bars[j - 1]["ts"].astimezone(p.session_tz).date() != day:
            j -= 1
    return i, j


def _mark(
    bars: Sequence[Bar], ts: list[dt.datetime], ev: Event, h: Horizon, span: tuple[int, int], *, p: SettlePolicy
) -> float | None:
    i, j = span
    if isinstance(h, int):
        return _px(bars[i + h - 1]["close"]) if i + h <= len(bars) else None
    if p.mark_buffer is not None:
        k = bisect.bisect_left(ts, ev.t0 + h)
        right = bisect.bisect_left if p.edges is Edges.CLOSED_OPEN else bisect.bisect_right
        if k < right(ts, ev.t0 + h + p.mark_buffer):
            return _px(bars[k]["close"])
    if p.mark_fallback and j > i:
        return _px(bars[j - 1]["close"])
    return None


def _entry(bars: Sequence[Bar], ts: list[dt.datetime], ev: Event, first: int, p: SettlePolicy) -> float | None:
    if p.entry is Entry.GIVEN:
        px = ev.entry
    elif p.entry is Entry.PRIOR_CLOSE:
        k = bisect.bisect_right(ts, ev.t0)
        px = bars[k - 1]["close"] if k > 0 else None
    elif first >= len(bars) or (p.entry_within is not None and bars[first]["ts"] >= ev.t0 + p.entry_within):
        px = None
    else:
        px = bars[first]["close" if p.entry is Entry.NEXT_CLOSE else "open"]
    return float(px) if px is not None and px > 0 else None


def _touch(b: Bar, entry: float, side: int, bar_: Barriers) -> tuple[bool, bool]:
    """(target touched, stop touched) on one bar; long-relative, mirrored for side < 0."""
    sgn = -1 if side < 0 else 1
    fav_px, adv_px = (b["high"], b["low"]) if sgn > 0 else (b["low"], b["high"])
    if bar_.unit == "pct":
        fav, adv = sgn * _pct(fav_px, entry), -sgn * _pct(adv_px, entry)
        return (bar_.target is not None and fav >= bar_.target, bar_.stop is not None and adv >= bar_.stop)
    return (
        bar_.target is not None and fav_px * sgn >= bar_.target * sgn,
        bar_.stop is not None and adv_px * sgn <= bar_.stop * sgn,
    )


def _race(
    bars: Sequence[Bar], i: int, j: int, entry: float, *, side: int, bar_: Barriers, p: SettlePolicy
) -> tuple[str, int | None, int | None]:
    for k in range(i, j):
        tgt, stp = _touch(bars[k], entry, side, bar_)
        if tgt or stp:
            both = "ambiguous" if p.tie is Tie.AMBIGUOUS else "stop"
            hit = both if (tgt and stp) else ("target" if tgt else "stop")
            mins = max(1, round((bars[k]["ts"] + p.bar - bars[i]["ts"]).total_seconds() / 60.0))
            return hit, k - i + 1, mins
    return "timeout", None, None


def _hmax(horizons: Sequence[Horizon]) -> Horizon:
    if not horizons:
        raise ValueError("label needs at least one horizon")
    if len({isinstance(h, int) for h in horizons}) != 1:
        raise ValueError("horizons are all durations or all bar counts, never a mix")
    return max(horizons, key=lambda h: h if isinstance(h, int) else h.total_seconds())


def _label(
    ev: Event,
    bars: Sequence[Bar],
    ts: list[dt.datetime],
    horizons: Sequence[Horizon],
    *,
    barriers: BarrierFn | None,
    p: SettlePolicy,
    now: dt.datetime,
) -> Label:
    hmax = _hmax(horizons)
    i, j = _window(bars, ts, ev, ev.window if ev.window is not None else hmax, p)
    out = Label(ev.key, ev.symbol, ev.t0, ev.side, Status.PENDING, window_bars=j - i)
    if isinstance(hmax, int):
        matured = stale = len(bars) - i >= hmax
    else:
        matured = now >= ev.t0 + hmax + p.settle_lag
        stale = now >= ev.t0 + hmax + p.stale_after
    if not matured and not p.early_touch:
        return out
    out.entry = entry = _entry(bars, ts, ev, i, p)
    if entry is None:
        out.status = Status.NO_DATA if matured and stale else Status.PENDING
        return out
    bar_ = barriers(ev, entry) if barriers else ev.barriers
    if bar_ is not None and j > i:
        out.hit, out.ttb_bars, out.ttb_min = _race(bars, i, j, entry, side=ev.side, bar_=bar_, p=p)
    if not matured and out.hit in (None, "timeout"):
        out.hit = out.ttb_bars = out.ttb_min = None  # early_touch: nothing decided yet
        return out
    for h in horizons:
        if not isinstance(h, int) and now < ev.t0 + h + p.settle_lag:
            out.rets[h] = out.marks[h] = None  # early_touch: this horizon is not over
            continue
        m = _mark(bars, ts, ev, h, _window(bars, ts, ev, h, p), p=p)
        out.marks[h] = None if m is None else float(m)
        out.rets[h] = None if m is None else _pct(float(m), entry)
    if j > i:
        out.max_high = float(max(b["high"] for b in bars[i:j]))
        out.min_low = float(min(b["low"] for b in bars[i:j]))
        up, dn = _pct(out.max_high, entry), _pct(out.min_low, entry)
        out.mfe_pct, out.mae_pct = (-dn, -up) if ev.side < 0 else (up, dn)
    if not matured:
        out.status = Status.OK  # decided early by a barrier touch
    elif out.rets.get(hmax) is None:
        out.status = Status.NO_DATA if stale else Status.PENDING
    else:
        out.status = Status.OK
    return out


def merge_spans(spans: Sequence[Span]) -> list[Span]:
    """Merge closed `[lo, hi]` time spans into sorted, non-overlapping ones.

    A batch's bars can then be read in one query per merged span. Spans that only touch at an end
    point merge; spans with a gap between them do not (time has no "adjacent" unit). A span may
    start before its event's t0: a `PRIOR_CLOSE` entry reaches back to the last bar at or before t0.

    Returns:
        The merged spans, sorted by start.
    """
    out: list[Span] = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def tape_spans(t0s: Sequence[dt.datetime], reach: dt.timedelta) -> list[Span]:
    """Return the merged `[t0, t0 + reach]` spans a batch of events needs (reach = window + mark buffer)."""
    return merge_spans([(t, t + reach) for t in t0s])


def label(
    events: Sequence[Event],
    bars: Mapping[str, Sequence[Bar]],
    horizons: Sequence[Horizon],
    *,
    barriers: BarrierFn | None = None,
    settle: SettlePolicy | None = None,
    now: dt.datetime,
) -> list[Label]:
    """Label every event against its symbol's ts-sorted bars.

    Args:
        events: The events, any order.
        bars: Per symbol, its bars sorted by `ts` (a symbol with none labels pending / no_data).
        horizons: All durations or all bar counts, never a mix (ValueError otherwise).
        barriers: Per-event barriers from the resolved entry; None reads `Event.barriers`.
        settle: The conventions; None is `SettlePolicy()`.
        now: The labelling instant. Nothing here reads a clock.

    Returns:
        One `Label` per event, in event order.
    """
    settle = settle or SettlePolicy()
    index = {sym: [b["ts"] for b in seq] for sym, seq in bars.items()}
    return [
        _label(ev, bars.get(ev.symbol, ()), index.get(ev.symbol, []), horizons, barriers=barriers, p=settle, now=now)
        for ev in events
    ]
