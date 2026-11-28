"""Tradier's response bodies as pydantic models: the vendor contract, written down.

`extra="ignore"`: a field Tradier adds is not drift. A field it removes or retypes that a row
needs fails validation, which the fetcher reports as `ContractViolation`.

Tradier serialises XML to JSON, so a collection of one arrives as a bare object and an empty
collection as `null`; `_listify` turns all three into a list before validation.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

__all__ = [
    "BarsItem",
    "BarsPayload",
    "ChainBody",
    "ChainItem",
    "ChainPayload",
    "ExpirationsBody",
    "Greeks",
    "HistoryBody",
    "OptionPayload",
    "Px",
    "QuotePayload",
    "QuotesBody",
    "TimesalesBody",
]


def _listify(v: Any) -> Any:
    if v is None:
        return []
    if isinstance(v, (dict, str)):
        return [v]
    return v


#: An optional vendor price. Tradier answers `NaN` (the string, or the bare token) for a price it
#: does not hold: its history carries sessions whose open, high and low are `NaN` beside a real
#: close and volume. The model lets a non-finite number through so the row builder can null that
#: ONE field and count it (`_rows.Finite`); refusing it here refuses the whole body, every good
#: row of it included, on every later fetch whose window covers that session.
#: Rows still refuse a non-finite number, so a field no builder cleans fails loud.
Px = Annotated[Decimal, Field(allow_inf_nan=True)] | None


class _Vendor(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)


class QuotePayload(_Vendor):
    """One element of `quotes.quote` (equity, index, ETF or option)."""

    symbol: str = Field(min_length=1)
    bid: Px = None
    ask: Px = None
    bidsize: int | None = None
    asksize: int | None = None
    last: Px = None
    last_volume: int | None = None
    open: Px = None
    high: Px = None
    low: Px = None
    close: Px = None
    prevclose: Px = None
    change: Px = None
    change_percentage: Px = None
    volume: int | None = None
    trade_date: int | None = None


def _names(v: Any) -> Any:
    """`_listify`, and a bare number is one name too (see `_Unmatched`)."""
    return [v] if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) else _listify(v)


class _Unmatched(_Vendor):
    """The names Tradier did not know, each as text or as a number.

    Its XML-to-JSON writes a name that reads as a number AS a JSON number: asked for `20140875`
    it lists `20140875`, for `1.5` it lists `1.5`, for `1E5` it lists `100000.0`; `000660` and
    `TRUE` stay strings, and a list mixes both (probed against the live API). Refusing the number
    called a symbol the vendor merely did not know a broken payload.
    """

    symbol: Annotated[list[str | int | float | Decimal], BeforeValidator(_names)] = []


class _Quotes(_Vendor):
    quote: Annotated[list[QuotePayload], BeforeValidator(_listify)] = []
    unmatched_symbols: _Unmatched | None = None


class QuotesBody(_Vendor):
    """`GET /markets/quotes`. A symbol Tradier does not know is listed in `unmatched_symbols`."""

    quotes: _Quotes | None = None


class _Dates(_Vendor):
    date: Annotated[list[dt.date], BeforeValidator(_listify)] = []


class ExpirationsBody(_Vendor):
    """`GET /markets/options/expirations`. `expirations: null` = none listed."""

    expirations: _Dates | None = None


class Greeks(_Vendor):
    """The ORATS block on a chain contract (`greeks=true`). Every field may be absent."""

    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    rho: float | None = None
    phi: float | None = None
    bid_iv: float | None = None
    mid_iv: float | None = None
    ask_iv: float | None = None
    smv_vol: float | None = None
    updated_at: str | None = None


class OptionPayload(_Vendor):
    """One element of `options.option`."""

    symbol: str = Field(min_length=1)
    strike: Decimal
    option_type: Literal["call", "put"]
    bid: Px = None
    ask: Px = None
    last: Px = None
    bidsize: int | None = None
    asksize: int | None = None
    last_volume: int | None = None
    volume: int | None = None
    average_volume: int | None = None
    open_interest: int | None = None
    open: Px = None
    high: Px = None
    low: Px = None
    close: Px = None
    prevclose: Px = None
    change: Px = None
    change_percentage: Px = None
    contract_size: int | None = None
    expiration_type: str | None = None
    trade_date: int | None = None
    greeks: Greeks | None = None


class _Options(_Vendor):
    option: Annotated[list[OptionPayload], BeforeValidator(_listify)] = []


class ChainBody(_Vendor):
    """`GET /markets/options/chains`. `options: null` = an empty chain."""

    options: _Options | None = None


class ChainItem(_Vendor):
    """One expiry's chain inside the chain fetcher's raw payload."""

    expiration: dt.date
    body: ChainBody


class ChainPayload(_Vendor):
    """What `TradierChain.extract` returns: the underlying's quote (or None) and each chain."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    quote: QuotesBody | None = None
    chains: list[ChainItem]


class _SeriesBar(_Vendor):
    timestamp: int | None = None
    open: Px = None
    high: Px = None
    low: Px = None
    close: Px = None
    vwap: Px = None
    volume: int | None = None


class _Series(_Vendor):
    data: Annotated[list[_SeriesBar], BeforeValidator(_listify)] = []


class TimesalesBody(_Vendor):
    """`GET /markets/timesales`. `series: null` = no bars in the window."""

    series: _Series | None = None


class _Day(_Vendor):
    date: dt.date
    open: Px = None
    high: Px = None
    low: Px = None
    close: Px = None
    volume: int | None = None


class _History(_Vendor):
    day: Annotated[list[_Day], BeforeValidator(_listify)] = []


class HistoryBody(_Vendor):
    """`GET /markets/history`. `history: null` = no bars in the window."""

    history: _History | None = None


class BarsItem(_Vendor):
    """One symbol's body inside the bar fetchers' raw payload."""

    symbol: str = Field(min_length=1)
    body: dict[str, Any]


class BarsPayload(_Vendor):
    """What the bar fetchers' `extract` returns: one Tradier body per symbol asked for."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)

    bars: list[BarsItem]
