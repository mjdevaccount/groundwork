"""vwap: the one session-VWAP definition (typical price, a missing volume withheld)."""

from __future__ import annotations

import pytest

from market_ports.vwap import session_vwap, typical_volume, vwap_series


def _b(h: float, lo: float, c: float, v: float | None) -> dict[str, float | None]:
    return {"high": h, "low": lo, "close": c, "volume": v}


def test_all_missing_volume_withholds_vwap_instead_of_summing_closes() -> None:
    """A session whose feed reports no volume once became sum(closes) and read as a price of 0.00."""
    vwap, used = session_vwap([_b(188, 186, 187, None), _b(189, 187, 188, None)])
    assert vwap is None
    assert used == 0


def test_partial_volume_is_typical_price_weighted_and_counted() -> None:
    bars = [_b(101, 99, 100, 10), _b(210, 190, 200, None), _b(112, 108, 110, 90)]
    vwap, used = session_vwap(bars)
    assert vwap == pytest.approx((100.0 * 10 + 110.0 * 90) / 100)  # the unmeasured bar: NO weight
    assert used == 2


def test_typical_not_close_is_the_price() -> None:
    # close sits at the high: a close-weighted VWAP would read 101, typical reads 100.333
    vwap, _ = session_vwap([_b(101, 99, 101, 5)])
    assert vwap == pytest.approx(301 / 3)


def test_zero_volume_bar_is_counted_but_weightless_and_missing_hlc_is_skipped() -> None:
    bars = [_b(101, 99, 100, 0), _b(103, 101, 102, 10), {"close": 500.0, "volume": 10}]
    assert typical_volume(bars[2]) is None
    vwap, used = session_vwap(bars)
    assert vwap == pytest.approx(102.0)
    assert used == 2
    assert session_vwap(None) == (None, 0)
    assert session_vwap([_b(101, 99, 100, 0)]) == (None, 1)


def test_running_series_is_point_in_time_and_ends_at_the_session_value() -> None:
    bars = [_b(101, 99, 100, None), _b(101, 99, 100, 10), _b(106, 104, 105, 30)]
    vw = vwap_series(bars)
    assert vw[0] is None
    assert vw[1] == pytest.approx(100.0)
    assert vw[2] == pytest.approx(session_vwap(bars)[0])
    assert vw[:2] == vwap_series(bars[:2])  # a prefix only: no look-ahead
