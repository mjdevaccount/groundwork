from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from pydantic import ValidationError

from market_ports import (
    Adjustment,
    AssetClass,
    Bar,
    ChainSnapshot,
    Expiration,
    Instrument,
    OptionQuote,
    OptionRight,
    Quote,
    Trade,
)

RECV = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)
BASE = {"source": "toy", "ts_recv": RECV}


def _oq(**kw: object) -> OptionQuote:
    fields = {
        "symbol": "AAA300104C00010000",
        "vendor_symbol": "AAA300104C00010000",
        "underlying": "AAA",
        "expiry": dt.date(2030, 1, 4),
        "strike": Decimal("10"),
        "right": OptionRight.CALL,
        **BASE,
        **kw,
    }
    return OptionQuote.model_validate(fields)


def test_rows_are_frozen() -> None:
    q = Quote(symbol="AAA", vendor_symbol="AAA", **BASE)
    with pytest.raises(ValidationError):
        q.bid = Decimal("1")  # type: ignore[misc]


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Quote.model_validate({"symbol": "AAA", "vendor_symbol": "AAA", "bidd": 1, **BASE})


def test_unknown_is_none_not_zero() -> None:
    q = Quote(symbol="AAA", vendor_symbol="AAA", **BASE)
    assert q.bid is None and q.volume is None and q.ts_event is None


def test_prices_keep_exact_decimals() -> None:
    q = Quote.model_validate({"symbol": "AAA", "vendor_symbol": "AAA", "bid": "0.1", "ask": Decimal("0.30"), **BASE})
    assert q.bid == Decimal("0.1") and isinstance(q.bid, Decimal)
    assert str(q.ask) == "0.30"


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_prices_are_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        Quote.model_validate({"symbol": "AAA", "vendor_symbol": "AAA", "bid": bad, **BASE})


def test_non_finite_floats_are_refused() -> None:
    with pytest.raises(ValidationError):
        _oq(theta=float("nan"))


def test_timestamps_must_be_aware_and_are_normalised_to_utc() -> None:
    with pytest.raises(ValidationError):
        Quote(symbol="AAA", vendor_symbol="AAA", source="toy", ts_recv=dt.datetime(2030, 1, 2, 15))  # noqa: DTZ001 -- the naive input refused
    est = dt.timezone(dt.timedelta(hours=-5))
    q = Quote(symbol="AAA", vendor_symbol="AAA", source="toy", ts_recv=dt.datetime(2030, 1, 2, 10, tzinfo=est))
    assert q.ts_recv == RECV and q.ts_recv.tzinfo == dt.UTC


def test_source_must_be_named() -> None:
    with pytest.raises(ValidationError):
        Quote(symbol="AAA", vendor_symbol="AAA", source="", ts_recv=RECV)


def test_negative_counts_are_refused() -> None:
    with pytest.raises(ValidationError):
        Quote(symbol="AAA", vendor_symbol="AAA", volume=-1, **BASE)


def test_bar_high_below_low_is_refused() -> None:
    kw = {"symbol": "AAA", "vendor_symbol": "AAA", "interval_s": 60, "ts_event": RECV, "adjustment": "raw", **BASE}
    with pytest.raises(ValidationError, match="high"):
        Bar.model_validate({**kw, "high": "1", "low": "2"})
    assert Bar.model_validate({**kw, "high": "2", "low": "1", "close": None}).close is None
    with pytest.raises(ValidationError):
        Bar.model_validate({**kw, "interval_s": 0})


def test_option_quote_bounds_greeks() -> None:
    assert _oq(delta=-1.0, gamma=0.0, vega=0.0, iv=0.2).delta == -1.0
    for bad in ({"delta": 1.5}, {"gamma": -0.01}, {"vega": -1.0}, {"iv": 0.0}, {"strike": "0"}):
        with pytest.raises(ValidationError):
            _oq(**bad)


def test_option_right_is_c_or_p() -> None:
    assert _oq(right="P").right is OptionRight.PUT
    with pytest.raises(ValidationError):
        _oq(right="call")


def test_chain_snapshot_holds_one_series() -> None:
    snap = ChainSnapshot(underlying="AAA", expiry=dt.date(2030, 1, 4), quotes=(_oq(),), **BASE)
    assert len(snap.quotes) == 1
    with pytest.raises(ValidationError, match="belongs to"):
        ChainSnapshot(underlying="AAA", expiry=dt.date(2030, 1, 5), quotes=(_oq(),), **BASE)
    with pytest.raises(ValidationError, match="belongs to"):
        ChainSnapshot(underlying="BBB", expiry=dt.date(2030, 1, 4), quotes=(_oq(),), **BASE)


def test_instrument_option_terms_all_or_none() -> None:
    opt = Instrument(
        symbol="AAA300104C00010000",
        vendor_symbol="x",
        asset_class=AssetClass.OPTION,
        underlying="AAA",
        expiry=dt.date(2030, 1, 4),
        strike=Decimal("10"),
        right=OptionRight.CALL,
        multiplier=100,
        **BASE,
    )
    assert opt.multiplier == 100
    with pytest.raises(ValidationError, match="needs underlying"):
        Instrument(symbol="X", vendor_symbol="X", asset_class=AssetClass.OPTION, **BASE)
    with pytest.raises(ValidationError, match="no strike"):
        Instrument(symbol="X", vendor_symbol="X", asset_class=AssetClass.EQUITY, strike=Decimal("1"), **BASE)


def test_instrument_reference_data_is_optional_text() -> None:
    bare = Instrument(symbol="AAA", vendor_symbol="AAA", asset_class=AssetClass.EQUITY, **BASE)
    assert bare.sector is None and bare.market_cap_class is None and bare.summary is None
    fund = Instrument(
        symbol="FFF", vendor_symbol="FFF", asset_class=AssetClass.FUND, category="Large Cap", family="Sponsor", **BASE
    )
    assert (fund.category, fund.family, fund.industry) == ("Large Cap", "Sponsor", None)
    with pytest.raises(ValidationError, match="Extra inputs"):
        Instrument(symbol="AAA", vendor_symbol="AAA", asset_class=AssetClass.EQUITY, zipcode="1", **BASE)  # type: ignore[call-arg]


def test_a_symbol_may_carry_an_equals_sign() -> None:
    from market_ports.queries import InstrumentsQuery

    assert InstrumentsQuery(symbols=["eurusd=x"]).symbols == ("EURUSD=X",)
    with pytest.raises(ValidationError):
        InstrumentsQuery(symbols=["=X"])


def test_trade_and_expiration_rows() -> None:
    t = Trade(symbol="AAA", vendor_symbol="AAA", price=Decimal("1.5"), size=10, sequence=7, cancel=True, **BASE)
    assert t.cancel and not t.correction and t.sequence == 7
    e = Expiration(underlying="AAA", expiry=dt.date(2030, 1, 4), **BASE)
    assert e.expiry.year == 2030


def test_corporate_actions_and_instrument_status() -> None:
    from market_ports import CorporateAction, CorporateActionKind, InstrumentState, InstrumentStatus

    on = {"symbol": "A", "vendor_symbol": "A", "ex_date": dt.date(2024, 6, 10), **BASE}
    split = CorporateAction(kind="split", ratio=10, **on)
    assert split.kind is CorporateActionKind.SPLIT and split.ratio == Decimal(10) and split.amount is None
    with pytest.raises(ValidationError, match="greater than 0"):
        CorporateAction(kind="dividend", amount=0, **on)
    with pytest.raises(ValidationError, match="a split carries a ratio and no amount"):
        CorporateAction(kind="split", amount=10, **on)
    with pytest.raises(ValidationError, match="a dividend carries an amount and no ratio"):
        CorporateAction(kind="dividend", amount=1, ratio=2, **on)
    assert CorporateAction(kind="capital_gain", amount="0.5", **on).ratio is None
    s = InstrumentStatus(symbol="A", vendor_symbol="A", state="not_found", **BASE)
    assert s.state is InstrumentState.NOT_FOUND and s.detail is None


def test_series_holdings_and_calendar_rows() -> None:
    from market_ports import CalendarEvent, FundHolding, Observation, SeriesVintage

    o = Observation(series_id="X", obs_date=dt.date(2026, 1, 1), value=None, units="lin", **BASE)
    assert o.value is None and o.vintage_date is None
    assert SeriesVintage(series_id="X", vintage_date=dt.date(2026, 1, 13), **BASE).vintage_date.day == 13
    h = FundHolding(fund="F", as_of=dt.date(2026, 11, 10), name="CASH", weight_pct="0.004721", **BASE)
    assert h.symbol is None and h.weight_pct == Decimal("0.004721")
    e = CalendarEvent(title="CPI", country="USD", ts_event="2026-11-12T08:30:00-05:00", **BASE)
    assert e.ts_event == dt.datetime(2026, 11, 12, 13, 30, tzinfo=dt.UTC) and e.actual_value is None


def test_a_bar_carries_an_optional_adjusted_close() -> None:
    b = Bar(
        symbol="A",
        vendor_symbol="A",
        interval_s=86400,
        ts_event=RECV,
        adjustment="split",
        close="10",
        adj_close="9.5",
        **BASE,
    )
    assert b.adj_close == Decimal("9.5") and b.adjustment is Adjustment.SPLIT and not b.partial
    with pytest.raises(ValidationError, match="adjustment"):
        Bar(symbol="A", vendor_symbol="A", interval_s=86400, ts_event=RECV, close="10", **BASE)
