"""labels.forward: each SettlePolicy field does exactly one thing, on hand-built bars."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from market_ports.labels import (
    Bar,
    Barriers,
    Edges,
    Entry,
    Event,
    Horizon,
    Label,
    SettlePolicy,
    Status,
    Tie,
    label,
    merge_spans,
    tape_spans,
)

M = dt.timedelta(minutes=1)
NY = ZoneInfo("America/New_York")
T0 = dt.datetime(2026, 10, 21, 14, 0, tzinfo=dt.UTC)  # 10:00 New York
NOW = T0 + dt.timedelta(days=1)


def _bars(
    closes: list[float], *, start: dt.datetime = T0, step: dt.timedelta = M, skip: tuple[int, ...] = ()
) -> list[dict[str, Any]]:
    """1-min bars at start + k*step with high/low = close +/- 0.5 (k in `skip` is a gap)."""
    return [
        {"ts": start + k * step, "open": c, "high": c + 0.5, "low": c - 0.5, "close": c}
        for k, c in enumerate(closes)
        if k not in skip
    ]


def _one(
    bars: Sequence[Bar], horizons: Sequence[Horizon], ev: Event | None = None, *, now: dt.datetime = NOW, **policy: Any
) -> Label:
    ev = ev or Event("e", "X", T0, side=1, entry=100.0)
    return label([ev], {"X": bars}, horizons, settle=SettlePolicy(**policy), now=now)[0]


def test_open_closed_window_excludes_the_trigger_bar_and_includes_t0_plus_h() -> None:
    bars = _bars([100, 101, 102, 103, 104, 105, 106])  # ts = T0 .. T0+6m
    lab = _one(bars, [5 * M], mark_buffer=None)
    assert lab.window_bars == 5  # T0+1 .. T0+5
    assert lab.max_high == 105.5 and lab.min_low == 100.5
    assert lab.rets[5 * M] == pytest.approx(5.0)  # last in-window close = 105


def test_closed_open_window_includes_t0_and_excludes_t0_plus_h() -> None:
    bars = _bars([100, 101, 102, 103, 104, 105, 106])
    lab = _one(bars, [5 * M], edges=Edges.CLOSED_OPEN, mark_buffer=None)
    assert lab.window_bars == 5  # T0 .. T0+4
    assert lab.max_high == 104.5 and lab.min_low == 99.5


def test_mark_prefers_the_buffer_bar_then_falls_back_inside_the_window() -> None:
    bars = _bars([100, 101, 102, 103, 104, 105, 106, 107])
    assert _one(bars, [5 * M], mark_buffer=2 * M).rets[5 * M] == pytest.approx(5.0)  # bar at T0+5
    gap = _bars([100, 101, 102, 103, 104, 105, 106, 107], skip=(4, 5, 6))
    assert _one(gap, [5 * M], mark_buffer=1 * M).rets[5 * M] == pytest.approx(3.0)  # fallback T0+3
    lab = _one(gap, [5 * M], mark_buffer=1 * M, mark_fallback=False)
    assert lab.rets[5 * M] is None and lab.status is Status.NO_DATA


def test_buffer_end_follows_the_window_edges() -> None:
    bars = _bars([100, 101, 102, 103, 104, 105, 106, 107], skip=(5, 6))  # next bar T0+7
    assert _one(bars, [5 * M], mark_buffer=2 * M, mark_fallback=False).rets[5 * M] == pytest.approx(7.0)
    lab = _one(bars, [5 * M], mark_buffer=2 * M, mark_fallback=False, edges=Edges.CLOSED_OPEN)
    assert lab.rets[5 * M] is None


def test_entries() -> None:
    bars = _bars([99, 100, 101, 102], start=T0 - M)  # T0-1 .. T0+2
    ev = Event("e", "X", T0 + 30 * dt.timedelta(seconds=1), side=1)
    assert _one(bars, [M], ev, entry=Entry.PRIOR_CLOSE).entry == 100.0  # bar starting T0
    assert _one(bars, [M], ev, entry=Entry.NEXT_CLOSE).entry == 101.0  # first bar after t0
    assert _one(bars, [M], ev, entry=Entry.NEXT_OPEN).entry == 101.0
    late = Event("e", "X", T0 - 5 * M, side=1)
    assert _one(bars, [M], late, entry=Entry.NEXT_CLOSE, entry_within=2 * M).entry is None


def test_pending_until_matured_then_no_data_only_once_stale() -> None:
    bars = _bars([100, 101])
    pol = {"settle_lag": 5 * M, "stale_after": 30 * M, "mark_fallback": False}
    assert _one(bars, [10 * M], now=T0 + 14 * M, **pol).status is Status.PENDING
    assert _one(bars, [10 * M], now=T0 + 16 * M, **pol).status is Status.PENDING  # may still land
    assert _one(bars, [10 * M], now=T0 + 41 * M, **pol).status is Status.NO_DATA
    assert _one([], [10 * M], now=T0 + 41 * M, entry=Entry.PRIOR_CLOSE).status is Status.NO_DATA


def test_side_aware_excursions_and_signed_return() -> None:
    bars = _bars([100, 102, 97, 99])
    up = _one(bars, [3 * M], Event("u", "X", T0, side=1, entry=100.0), mark_buffer=None)
    dn = _one(bars, [3 * M], Event("d", "X", T0, side=-1, entry=100.0), mark_buffer=None)
    assert (up.mfe_pct, up.mae_pct) == pytest.approx((2.5, -3.5))
    assert (dn.mfe_pct, dn.mae_pct) == pytest.approx((3.5, -2.5))
    assert up.signed(3 * M) == pytest.approx(-1.0) and dn.signed(3 * M) == pytest.approx(1.0)
    assert _one(bars, [3 * M], Event("z", "X", T0, entry=100.0)).signed(3 * M) is None


def test_barrier_race_order_ttb_and_ties() -> None:
    bars = _bars([100, 100.2, 100.9, 98.0])  # target 1% first touched at T0+2
    ev = Event("e", "X", T0, side=1, entry=100.0, barriers=Barriers(1.0, 1.0))
    lab = _one(bars, [3 * M], ev, mark_buffer=None)
    assert (lab.hit, lab.ttb_bars, lab.ttb_min) == ("target", 2, 2)
    wide = [{"ts": T0 + M, "open": 100, "high": 102, "low": 98, "close": 100}]
    assert _one(wide, [M], ev).hit == "stop"
    assert _one(wide, [M], ev, tie=Tie.AMBIGUOUS).hit == "ambiguous"
    short = Event("s", "X", T0, side=-1, entry=100.0, barriers=Barriers(1.0, 1.0))
    lab = _one(bars, [3 * M], short, mark_buffer=None)
    assert (lab.hit, lab.ttb_bars) == ("stop", 2)  # high 101.4 at T0+2
    dump = _bars([100, 99.8, 98.0])
    assert _one(dump, [2 * M], short, mark_buffer=None).hit == "target"  # low 97.5 at T0+2
    calm = Event("c", "X", T0, side=1, entry=100.0, barriers=Barriers(5.0, 5.0))
    assert _one(bars, [3 * M], calm).hit == "timeout"


def test_price_barriers_mirror_for_shorts() -> None:
    bars = _bars([100, 99, 98])
    ev = Event("p", "X", T0, side=-1, entry=100.0, barriers=Barriers(97.6, 103.0, "price"))
    assert _one(bars, [2 * M], ev).hit == "target"  # low 97.5 <= 97.6


def test_early_touch_decides_before_maturity_and_otherwise_waits() -> None:
    bars = _bars([100, 102])
    ev = Event("e", "X", T0, side=1, entry=100.0, barriers=Barriers(1.0, 1.0))
    lab = _one(bars, [30 * M], ev, now=T0 + 2 * M, early_touch=True)
    assert lab.status is Status.OK and lab.hit == "target" and lab.rets[30 * M] is None
    calm = Event("c", "X", T0, side=1, entry=100.0, barriers=Barriers(9.0, 9.0))
    lab = _one(bars, [30 * M], calm, now=T0 + 2 * M, early_touch=True)
    assert lab.status is Status.PENDING and lab.hit is None


def test_bar_count_horizons_for_daily_series() -> None:
    day = dt.timedelta(days=1)
    bars = _bars([100, 101, 102, 103], step=day)
    lab = _one(bars, [2], Event("d", "X", T0, side=1), entry=Entry.NEXT_OPEN, bar=day)
    assert lab.entry == 101 and lab.rets[2] == pytest.approx((102 - 101) / 101 * 100)
    assert _one(bars, [5], Event("d", "X", T0, side=1), entry=Entry.NEXT_OPEN).status is Status.PENDING


def test_session_bound_never_reaches_the_next_session() -> None:
    late = dt.datetime(2026, 10, 21, 19, 58, tzinfo=dt.UTC)  # 15:58 New York
    bars = _bars([100, 101, 102], start=late) + _bars([150], start=late + dt.timedelta(hours=18))
    ev = Event("s", "X", late, side=1, entry=100.0)
    lab = _one(
        bars,
        [dt.timedelta(days=1)],
        ev,
        now=late + dt.timedelta(days=2),
        mark_buffer=None,
        session_bound=True,
        session_tz=NY,
    )
    assert lab.max_high == 102.5 and lab.rets[dt.timedelta(days=1)] == pytest.approx(2.0)


def test_horizons_must_not_mix_units() -> None:
    with pytest.raises(ValueError, match="never a mix"):
        _one(_bars([100]), [M, 2])


def test_tape_spans_merge_overlaps_and_keep_gaps() -> None:
    r = 10 * M
    got = tape_spans([T0 + 5 * M, T0, T0 + 30 * M, T0 + 40 * M], r)
    assert got == [(T0, T0 + 15 * M), (T0 + 30 * M, T0 + 50 * M)]
    assert tape_spans([], r) == []


def test_merge_spans_takes_spans_that_reach_back_before_t0() -> None:
    # a PRIOR_CLOSE event reaches back to its prior bar: the span starts before t0 and can
    # swallow an earlier event's span
    got = merge_spans([(T0 + 30 * M, T0 + 40 * M), (T0 - 600 * M, T0 + 5 * M), (T0 + 3 * M, T0 + 31 * M)])
    assert got == [(T0 - 600 * M, T0 + 40 * M)]
    assert merge_spans([(T0, T0), (T0 + M, T0 + M)]) == [(T0, T0), (T0 + M, T0 + M)]


def test_session_bound_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="session_tz"):
        SettlePolicy(session_bound=True)


def test_session_bound_reads_the_date_in_the_injected_zone() -> None:
    # 23:30 New York is 03:30 UTC the next day; the window [t0, t0+1h] stays on one NY date
    late = dt.datetime(2026, 10, 22, 3, 30, tzinfo=dt.UTC)
    bars = _bars([100, 101, 102], start=late, step=10 * M)
    ev = Event("s", "X", late - M, side=1, entry=100.0)
    kw: dict[str, Any] = {"now": late + dt.timedelta(days=1), "mark_buffer": None, "session_bound": True}
    assert _one(bars, [dt.timedelta(hours=1)], ev, session_tz=NY, **kw).window_bars == 3
    # read 4h west of UTC (New York's offset that day) t0 and the bars share 21 Oct; read at
    # UTC+20:30 t0 is 23:59 on the 22nd and every bar is on the 23rd: the window empties
    west = dt.timezone(dt.timedelta(hours=-4))
    assert _one(bars, [dt.timedelta(hours=1)], ev, session_tz=west, **kw).window_bars == 3
    east = dt.timezone(dt.timedelta(hours=20, minutes=30))
    assert _one(bars, [dt.timedelta(hours=1)], ev, session_tz=east, **kw).window_bars == 0


def test_a_symbol_with_no_bars_is_no_data_once_stale() -> None:
    ev = Event("e", "X", T0, side=1)
    got = label([ev], {}, [M], settle=SettlePolicy(entry=Entry.NEXT_CLOSE), now=NOW)[0]
    assert got.status is Status.NO_DATA and got.entry is None
    assert label([], {}, [M], now=NOW) == []


def test_label_needs_a_horizon() -> None:
    with pytest.raises(ValueError, match="at least one horizon"):
        label([Event("e", "X", T0)], {}, [], now=NOW)
