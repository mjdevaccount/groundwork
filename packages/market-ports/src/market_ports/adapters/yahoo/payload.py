"""yfinance's answer -> the adapter's recorded payload, and that payload -> rows.

`extract` turns each symbol's `history()` DataFrame and `get_history_metadata()` into plain JSON
(`frame_payload`), so `transform` is pure and the contract kit replays recorded answers with no
pandas or network:

    {"symbols": [{"symbol": "ABC", "vendor_symbol": "ABC",
                  "meta": {"instrumentType": "EQUITY", "exchangeTimezoneName": "America/New_York",
                           "regularEnd": <epoch s of the current regular session's close>},
                  "rows": [{"t": "<ISO instant with the exchange offset>", "Open": 1.5, ...,
                            "Dividends": 0, "Stock Splits": 0}, ...]}]}

WHY A SYMBOL HAS NO ROWS is read from the metadata, not from yfinance's log lines. yfinance logs
"possibly delisted; no price data found" for ANY empty window, a live symbol's weekend included,
so that wording is not evidence. Yahoo's chart metadata is: a symbol it knows comes back with an
`instrumentType` and an exchange timezone even when the window is empty (`no_data`); a symbol it
has no definition for comes back without them (`not_found`). That reading is only made after the
session observer saw Yahoo answer (`session.py`); without that evidence `extract` raises
`Unverified` and no status is invented.

A bar whose interval had not ended when Yahoo answered is `partial`: today's session bar before
the regular close (`regularEnd`), or an intraday bar whose end is after the receipt time.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from market_ports.adapters._util import dec, drift, session_start
from market_ports.fetcher import Receipt
from market_ports.models import (
    Adjustment,
    Bar,
    CorporateAction,
    CorporateActionKind,
    InstrumentState,
    InstrumentStatus,
    Row,
)
from market_ports.queries import DAILY, ActionsQuery, BarsQuery

__all__ = ["META_KEYS", "action_rows", "bar_rows", "frame_payload"]

#: The metadata keys kept in the payload (the rest is display data).
META_KEYS = ("instrumentType", "exchangeTimezoneName", "currency")


def _cell(value: Any) -> Any:
    item = getattr(value, "item", None)
    if callable(item):
        value = item()
    if isinstance(value, float):
        return dec(value)
    return value


def _regular_end(meta: Mapping[str, Any] | None) -> int | None:
    period = (meta or {}).get("currentTradingPeriod")
    end = period.get("regular", {}).get("end") if isinstance(period, Mapping) else None
    return end if isinstance(end, int) else None


def frame_payload(
    symbol: str, vendor_symbol: str, frames: Sequence[Any], meta: Mapping[str, Any] | None
) -> dict[str, Any]:
    """One symbol's DataFrames (objects with `.index`, `.columns`, `.itertuples`) as one JSON body."""
    rows: list[dict[str, Any]] = []
    for frame in frames:
        if frame is None or not len(frame.index):
            continue
        columns = [str(c) for c in frame.columns]
        for ts, values in zip(frame.index, frame.itertuples(index=False, name=None), strict=True):
            rows.append({"t": ts.isoformat(), **{c: _cell(v) for c, v in zip(columns, values, strict=True)}})
    kept: dict[str, Any] = {k: meta[k] for k in META_KEYS if meta and meta.get(k) is not None}
    if (end := _regular_end(meta)) is not None:
        kept["regularEnd"] = end
    return {"symbol": symbol, "vendor_symbol": vendor_symbol, "meta": kept, "rows": rows}


class _Meta(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    instrumentType: str | None = None
    exchangeTimezoneName: str | None = None
    regularEnd: int | None = None


class _Row(BaseModel):
    """One frame row. The four price columns must be present (null allowed); a renamed column fails."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", populate_by_name=True)

    t: AwareDatetime
    open: Decimal | None = Field(alias="Open")
    high: Decimal | None = Field(alias="High")
    low: Decimal | None = Field(alias="Low")
    close: Decimal | None = Field(alias="Close")
    adj_close: Decimal | None = Field(default=None, alias="Adj Close")
    volume: int | None = Field(default=None, alias="Volume")
    dividends: Decimal | None = Field(default=None, alias="Dividends")
    splits: Decimal | None = Field(default=None, alias="Stock Splits")
    capital_gains: Decimal | None = Field(default=None, alias="Capital Gains")


class _Symbol(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    symbol: str
    vendor_symbol: str
    meta: _Meta
    rows: list[dict[str, Any]]


class _Payload(BaseModel):
    symbols: list[_Symbol]


def _need(i: int, sym: _Symbol, columns: Sequence[str]) -> None:
    if sym.rows:
        for col in columns:
            if col not in sym.rows[0]:
                raise drift(("symbols", i, "rows", 0, col), f"column {col!r} missing from the frame")


def _status(sym: _Symbol, what: str, receipt: Receipt) -> InstrumentStatus:
    if sym.meta.instrumentType or sym.meta.exchangeTimezoneName:
        state, detail = InstrumentState.NO_DATA, f"no {what} in the range"
    else:
        state, detail = InstrumentState.NOT_FOUND, "Yahoo returned no definition for the symbol"
    return InstrumentStatus(
        symbol=sym.symbol,
        vendor_symbol=sym.vendor_symbol,
        state=state,
        detail=detail,
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


def _partial(query: BarsQuery, sym: _Symbol, day: dt.date, ts_event: dt.datetime, received: dt.datetime) -> bool:
    if query.interval_s != DAILY:
        return ts_event + dt.timedelta(seconds=query.interval_s) > received
    end = sym.meta.regularEnd
    if end is None:
        return False
    close = dt.datetime.fromtimestamp(end, dt.UTC)
    return day == close.date() and received < close


def bar_rows(payload: Any, receipt: Receipt, *, query: BarsQuery, basis: Adjustment) -> Sequence[Row]:
    """The bars inside `[start, end)` per symbol, then a status for a symbol with none.

    Raises:
        pydantic.ValidationError: the payload broke the vendor contract.
    """
    body = _Payload.model_validate(payload)
    daily = query.interval_s == DAILY
    out: list[Row] = []
    for i, sym in enumerate(body.symbols):
        _need(i, sym, ["Adj Close"] if basis is Adjustment.SPLIT else [])
        index = (sym.meta.instrumentType or "").upper() == "INDEX"
        bars: list[Row] = []
        for raw in sym.rows:
            r = _Row.model_validate(raw)
            day = r.t.date()  # the exchange-local date: the frame index carries the exchange offset
            ts = session_start(day) if daily else r.t.astimezone(dt.UTC)
            if not query.contains(ts):
                continue
            if all(p is None for p in (r.open, r.high, r.low, r.close)):
                receipt.drop("no_prices")
                continue
            bars.append(
                Bar(
                    symbol=sym.symbol,
                    vendor_symbol=sym.vendor_symbol,
                    interval_s=query.interval_s,
                    ts_event=ts,
                    trade_date=day if daily else None,
                    adjustment=basis,
                    partial=_partial(query, sym, day, ts, receipt.received_at),
                    open=r.open,
                    high=r.high,
                    low=r.low,
                    close=r.close,
                    adj_close=r.adj_close if basis is Adjustment.SPLIT else None,
                    volume=None if index and r.volume == 0 else r.volume,  # an index's 0 means "none"
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        out += bars or [_status(sym, "bars", receipt)]
    return out


_ACTIONS = (
    ("dividends", CorporateActionKind.DIVIDEND),
    ("splits", CorporateActionKind.SPLIT),
    ("capital_gains", CorporateActionKind.CAPITAL_GAIN),
)


def action_rows(payload: Any, receipt: Receipt, *, query: ActionsQuery) -> Sequence[Row]:
    """Dividends, splits and capital gains with `start <= ex_date < end`; a status for a symbol with none.

    Raises:
        pydantic.ValidationError: the payload broke the vendor contract.
    """
    body = _Payload.model_validate(payload)
    out: list[Row] = []
    for i, sym in enumerate(body.symbols):
        _need(i, sym, ["Dividends", "Stock Splits"])
        events: list[Row] = []
        for raw in sym.rows:
            r = _Row.model_validate(raw)
            day = r.t.date()
            if not query.contains(day):
                continue
            for name, kind in _ACTIONS:
                value: Decimal | None = getattr(r, name)
                if value is None or value <= 0:
                    continue
                measure = {"ratio": value} if kind is CorporateActionKind.SPLIT else {"amount": value}
                events.append(
                    CorporateAction(
                        symbol=sym.symbol,
                        vendor_symbol=sym.vendor_symbol,
                        kind=kind,
                        ex_date=day,
                        source=receipt.source,
                        ts_recv=receipt.received_at,
                        **measure,
                    )
                )
        out += events or [_status(sym, "corporate actions", receipt)]
    return out
