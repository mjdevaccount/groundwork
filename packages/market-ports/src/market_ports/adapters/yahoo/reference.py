"""The yfinance reference fetchers: fundamentals (`Ticker.info`) and earnings (`get_earnings_dates`).

Same machinery as the bar fetchers (`fetchers.py`): each call runs on a worker thread through the
adapter's `MeteredSession`, one budget permit per REAL request, inside `SessionSwap.around` under
`YF_LOCK`. What differs is the evidence: these endpoints are not the chart, so the observer's
`ApiAnswer`s (`session.API_PATHS`) decide what an empty answer means.

`extract` returns plain JSON so `transform` is pure and replayable:

    FUNDAMENTALS {"symbols": [{"symbol": "ABC", "vendor_symbol": "ABC", "found": true,
                               "info": {<INFO_KEYS that Yahoo sent>}}]}
    EARNINGS     {"symbols": [{"symbol": "ABC", "vendor_symbol": "ABC", "found": true,
                               "rows": [{"t": "<ISO instant, exchange offset>", "EPS Estimate": 1.2,
                                         "Reported EPS": 1.3, "Surprise(%)": 8.3}, ...]}]}

How one symbol's call ends:

- `YFRateLimitError` -> `RateLimited`; a budget refusal -> `BudgetExhausted`.
- The endpoint answered 2xx -> `found`: a `Fundamentals` row; earnings rows inside the range, or
  an `InstrumentStatus` `no_data` when there are none.
- The fundamentals summary answered 404 -> an `InstrumentStatus` `not_found`.
- No answer, another status, or a failed request -> `Unverified` / `VendorError`: yfinance logs
  and swallows these, so an empty answer alone is evidence of nothing.
- Any other exception propagates (a bug to see, not a tier to fall through).

UNITS. Yahoo publishes `dividendYield` in PERCENT (`1.18` is 1.18%) beside
`trailingAnnualDividendYield` as a fraction; the row holds both as fractions. Every other ratio
Yahoo sends is already a fraction.

yfinance memoises the earnings-calendar page for the life of the process (`YfData.cache_get`, an
`lru_cache`), so a long-running process would serve one answer forever; the earnings fetcher
clears that memo before it asks, and the page is requested again.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar, override

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from market_ports.adapters._util import dec, require_extra
from market_ports.adapters.yahoo.aliases import to_yahoo
from market_ports.adapters.yahoo.fetchers import TickerFactory
from market_ports.adapters.yahoo.session import (
    YF_LOCK,
    CallObserver,
    SessionSwap,
    import_vendor,
    loop_lock,
    metered_session,
    observing,
    permit_from,
)
from market_ports.errors import RateLimited, Unverified, VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.hooks import AttemptFailedEvent
from market_ports.http import FetchContext
from market_ports.models import EarningsEvent, Fundamentals, InstrumentState, InstrumentStatus, Row
from market_ports.queries import EarningsQuery, FundamentalsQuery

__all__ = ["INFO_KEYS", "YahooEarnings", "YahooFundamentals", "earnings_limit"]

#: The `Ticker.info` keys kept in the payload (the rest is display data).
INFO_KEYS = (
    "quoteType",
    "currency",
    "currentPrice",
    "regularMarketPrice",
    "marketCap",
    "sharesOutstanding",
    "averageVolume",
    "fiftyTwoWeekHigh",
    "fiftyTwoWeekLow",
    "trailingPE",
    "forwardPE",
    "beta",
    "dividendYield",
    "trailingAnnualDividendYield",
    "shortPercentOfFloat",
    "profitMargins",
    "revenueGrowth",
)

#: Yahoo's cap on one earnings-calendar page.
_MAX_EARNINGS = 100
#: Scheduled releases Yahoo lists ahead of the last reported one.
_SCHEDULED_AHEAD = 4


def earnings_limit(query: EarningsQuery, today: dt.date) -> int:
    """How many calendar rows to ask for so the page reaches back to `query.start` (capped at 100).

    The page starts at the furthest scheduled release and runs back one row a quarter.
    """
    back = max(0, (today - query.start).days)
    return max(_SCHEDULED_AHEAD, min(_MAX_EARNINGS, math.ceil(back / 91) + _SCHEDULED_AHEAD + 1))


def _default_factory(vendor_symbol: str, session: Any) -> Any:
    yf = require_extra("yfinance", "yfinance")
    return yf.Ticker(vendor_symbol, session=session)


class _Reference[Q: (FundamentalsQuery, EarningsQuery)](Fetcher[Q, Row], abstract=True):
    #: The `API_PATHS` key whose answer is the evidence.
    api: ClassVar[str]

    def __init__(self, *, ticker: TickerFactory | None = None, session: Any = None, proxy: str | None = None) -> None:
        self._ticker: TickerFactory = ticker or _default_factory
        self._session = session
        self._proxy = proxy
        self._swap = SessionSwap()

    def _ask(self, t: Any, query: Q, ctx: FetchContext) -> dict[str, Any]:
        raise NotImplementedError  # pragma: no cover - both subclasses define it

    async def _one(self, ctx: FetchContext, query: Q, symbol: str) -> dict[str, Any]:
        yf_exc = require_extra("yfinance.exceptions", "yfinance")
        vendor = to_yahoo(symbol)
        obs = CallObserver(permit=permit_from(asyncio.get_running_loop(), ctx.acquire_permit))

        def run() -> dict[str, Any]:
            with YF_LOCK, self._swap.around(), observing(obs):
                return self._ask(self._ticker(vendor, self._session), query, ctx)

        try:
            async with loop_lock():
                body = await asyncio.to_thread(run)
        except yf_exc.YFRateLimitError as exc:
            if obs.refused is not None:
                raise obs.refused from None
            ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, 429, type(exc).__name__))
            raise RateLimited(ctx.provider, f"Yahoo rate-limited {vendor}", 429) from exc
        except Exception as exc:
            if obs.refused is not None:
                raise obs.refused from None
            if not obs.failures and not any(not a.ok for a in obs.api):
                raise  # not tied to a failed request: a bug to see
            raise Unverified(ctx.provider, f"{vendor}: the {self.api} request failed ({type(exc).__name__})") from exc
        if obs.refused is not None:
            raise obs.refused
        for name in obs.failures:
            ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, None, name))
        return {"symbol": symbol, "vendor_symbol": vendor, "found": _found(ctx, obs, self.api, vendor), **body}

    def _ensure_session(self) -> None:
        if self._session is None:
            self._session = metered_session(proxy=self._proxy)

    @override
    async def extract(self, query: Q, ctx: FetchContext) -> Any:
        await import_vendor()  # a cold first import must not stall the loop (`session.import_vendor`)
        self._ensure_session()
        return {"symbols": [await self._one(ctx, query, s) for s in query.symbols]}


def _found(ctx: FetchContext, obs: CallObserver, api: str, vendor: str) -> bool:
    """Whether Yahoo said it knows the symbol (2xx) or does not (404); raises when it said neither."""
    seen = [a for a in obs.api if a.api == api]
    if any(a.ok for a in seen):
        return True
    if seen and seen[-1].status == 404:
        return False
    if seen:
        ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, seen[-1].status, "Refused"))
        raise VendorError(ctx.provider, f"{vendor}: Yahoo's {api} answered HTTP {seen[-1].status}", seen[-1].status)
    why = f"failed ({obs.failures[-1]})" if obs.failures else "was never answered"
    raise Unverified(ctx.provider, f"{vendor}: the {api} request {why}; empty is not evidence")


class _Symbol(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    symbol: str
    vendor_symbol: str
    found: bool


def _status(sym: _Symbol, state: InstrumentState, detail: str, receipt: Receipt) -> InstrumentStatus:
    return InstrumentStatus(
        symbol=sym.symbol,
        vendor_symbol=sym.vendor_symbol,
        state=state,
        detail=detail,
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


# -- FUNDAMENTALS -----------------------------------------------------------------------------------
class _Info(BaseModel):
    """The kept `Ticker.info` keys; a number that is not one is drift (`dec` raises)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    quoteType: str | None = None
    currency: str | None = None
    currentPrice: Any = None
    regularMarketPrice: Any = None
    marketCap: Any = None
    sharesOutstanding: int | None = Field(default=None, ge=0)
    averageVolume: int | None = Field(default=None, ge=0)
    fiftyTwoWeekHigh: Any = None
    fiftyTwoWeekLow: Any = None
    trailingPE: Any = None
    forwardPE: Any = None
    beta: Any = None
    dividendYield: Any = None
    trailingAnnualDividendYield: Any = None
    shortPercentOfFloat: Any = None
    profitMargins: Any = None
    revenueGrowth: Any = None


class _InfoSymbol(_Symbol):
    info: _Info


class _InfoPayload(BaseModel):
    symbols: list[_InfoSymbol]


def _pct(value: Any) -> Decimal | None:
    d = dec(value)
    return None if d is None else d / 100


def fundamentals_rows(payload: Any, receipt: Receipt) -> Sequence[Row]:
    """One `Fundamentals` per symbol Yahoo knows; an `InstrumentStatus` `not_found` per one it does not.

    Raises:
        pydantic.ValidationError: the payload broke the vendor contract.
    """
    out: list[Row] = []
    for sym in _InfoPayload.model_validate(payload).symbols:
        if not sym.found:
            out.append(_status(sym, InstrumentState.NOT_FOUND, "Yahoo has no summary for the symbol", receipt))
            continue
        i = sym.info
        out.append(
            Fundamentals(
                symbol=sym.symbol,
                vendor_symbol=sym.vendor_symbol,
                instrument_type=i.quoteType,
                currency=i.currency,
                price=dec(i.currentPrice) if dec(i.currentPrice) is not None else dec(i.regularMarketPrice),
                market_cap=dec(i.marketCap),
                shares_outstanding=i.sharesOutstanding,
                average_volume=i.averageVolume,
                high_52w=dec(i.fiftyTwoWeekHigh),
                low_52w=dec(i.fiftyTwoWeekLow),
                pe_trailing=dec(i.trailingPE),
                pe_forward=dec(i.forwardPE),
                beta=dec(i.beta),
                dividend_yield=_pct(i.dividendYield),
                trailing_dividend_yield=dec(i.trailingAnnualDividendYield),
                short_pct_float=dec(i.shortPercentOfFloat),
                profit_margin=dec(i.profitMargins),
                revenue_growth=dec(i.revenueGrowth),
                source=receipt.source,
                ts_recv=receipt.received_at,
            )
        )
    return out


class YahooFundamentals(_Reference[FundamentalsQuery]):
    """The fundamentals snapshot (`FUNDAMENTALS`) from `Ticker.info`.

    Args:
        ticker: replaces `yfinance.Ticker` (tests).
        session: the session yfinance sends through (default: a `MeteredSession` built at first use).
        proxy: send every request through this proxy URL.
    """

    query_model: ClassVar[type[BaseModel]] = FundamentalsQuery
    api: ClassVar[str] = "quoteSummary"

    @override
    def _ask(self, t: Any, query: FundamentalsQuery, ctx: FetchContext) -> dict[str, Any]:
        info: Mapping[str, Any] = t.info or {}
        return {"info": {k: _plain(info[k]) for k in INFO_KEYS if info.get(k) is not None}}

    @override
    def transform(self, query: FundamentalsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        return fundamentals_rows(data, receipt)


# -- EARNINGS ---------------------------------------------------------------------------------------
class _EarningsRow(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", populate_by_name=True)

    t: AwareDatetime
    eps_estimate: Any = Field(default=None, alias="EPS Estimate")
    eps_reported: Any = Field(default=None, alias="Reported EPS")
    surprise_pct: Any = Field(default=None, alias="Surprise(%)")


class _EarningsSymbol(_Symbol):
    rows: list[_EarningsRow]


class _EarningsPayload(BaseModel):
    symbols: list[_EarningsSymbol]


def earnings_rows(payload: Any, receipt: Receipt, *, query: EarningsQuery) -> Sequence[Row]:
    """The releases dated inside `[start, end)` per symbol, then a status for a symbol with none.

    Raises:
        pydantic.ValidationError: the payload broke the vendor contract.
    """
    out: list[Row] = []
    for sym in _EarningsPayload.model_validate(payload).symbols:
        events: list[Row] = []
        for r in sym.rows:
            day = r.t.date()  # the exchange-local date: the page's instants carry the exchange offset
            if not query.contains(day):
                continue
            events.append(
                EarningsEvent(
                    symbol=sym.symbol,
                    vendor_symbol=sym.vendor_symbol,
                    ts_event=r.t,
                    event_date=day,
                    eps_estimate=dec(r.eps_estimate),
                    eps_reported=dec(r.eps_reported),
                    surprise_pct=dec(r.surprise_pct),
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        if not events:
            state = InstrumentState.NO_DATA if sym.found else InstrumentState.NOT_FOUND
            events.append(_status(sym, state, "no earnings releases in the range", receipt))
        out += events
    return out


def _plain(value: Any) -> Any:
    """A frame cell as plain JSON: numpy scalars unwrapped, NaN as None."""
    item = getattr(value, "item", None)
    if callable(item):
        value = item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _frame_rows(frame: Any) -> list[dict[str, Any]]:
    if frame is None or not len(frame.index):
        return []
    columns = [str(c) for c in frame.columns]
    return [
        {"t": ts.isoformat(), **{c: _plain(v) for c, v in zip(columns, values, strict=True)}}
        for ts, values in zip(frame.index, frame.itertuples(index=False, name=None), strict=True)
    ]


class YahooEarnings(_Reference[EarningsQuery]):
    """Scheduled and reported earnings releases (`EARNINGS`) from `get_earnings_dates`.

    The calendar page is one request per symbol; it reaches back at most 100 releases
    (`earnings_limit`). Arguments as `YahooFundamentals`.
    """

    query_model: ClassVar[type[BaseModel]] = EarningsQuery
    api: ClassVar[str] = "earnings"

    @override
    def _ask(self, t: Any, query: EarningsQuery, ctx: FetchContext) -> dict[str, Any]:
        data = require_extra("yfinance.data", "yfinance")
        data.YfData.cache_get.cache_clear()  # module docstring: the page is memoised per process
        frame = t.get_earnings_dates(limit=earnings_limit(query, ctx.clock().date()))
        return {"rows": _frame_rows(frame)}

    @override
    def transform(self, query: EarningsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        return earnings_rows(data, receipt, query=query)
