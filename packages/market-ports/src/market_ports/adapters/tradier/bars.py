"""Tradier bars: `GET /markets/timesales` (`BARS_INTRADAY`) and `/markets/history` (`BARS_DAILY`).

Both take the common `BarsQuery`, `[start, end)`, and ask Tradier one symbol at a time. Tradier
takes inclusive bounds in its own forms, so each fetcher converts at the edge and filters what
comes back to the half-open range:

- history: `start` / `end` session dates; `end` is sent as the last session wanted (`end - 1
  day`). Bars are split-adjusted (`Adjustment.SPLIT`, Tradier's documented basis).
- timesales: `start` / `end` as `YYYY-MM-DD HH:MM` in New York time; bars are as traded
  (`Adjustment.RAW`). The session filter (`open` = regular hours, `all` = extended) is fixed
  when the provider is built.

The raw payload `extract` returns (and recorded cases hold) is `{"bars": [{"symbol": "<SYM>",
"body": <Tradier body>}]}`. A symbol with no bar in the range is an `InstrumentStatus`
`no_data` (Tradier answered, with nothing): Tradier answers an unknown symbol the same way
(`history: null` / `series: null`), so it is never reported as `not_found`. A bar with no
timestamp, or a day with no close, is left out and counted (`no_timestamp`, `no_close`).

Tradier answers `NaN` for a price it does not hold: its history carries sessions whose open,
high and low are `NaN` beside a real close and volume. That one field is None on the bar and
counted (`out_of_range:<field>`); the bar and the body's other bars stand. A `NaN` close is no
close.

A bar whose interval had not ended when Tradier answered is `partial`: a session bar before
that session's close, an intraday bar still open. The close is the bound calendar's real bell
(`calendar=`, a `market_ports.time.SessionCalendar`: an early close included); with no calendar,
or one that cannot say, it is 16:00 New York, the full day's bell, so a half-day bar can read
partial late but never final early.
"""

from __future__ import annotations

import datetime as dt
from abc import abstractmethod
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar, Literal, override
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from market_ports.adapters._util import refuse, session_start
from market_ports.adapters.tradier._payloads import BarsPayload, HistoryBody, TimesalesBody
from market_ports.adapters.tradier._rows import Finite
from market_ports.adapters.tradier.rest import PRODUCTION_URL, _Rest
from market_ports.fetcher import Receipt
from market_ports.http import FetchContext
from market_ports.models import Adjustment, Bar, InstrumentState, InstrumentStatus, Row
from market_ports.queries import DAILY, BarsQuery
from market_ports.time import SessionCalendar

__all__ = ["INTERVALS", "NEW_YORK", "TradierHistory", "TradierTimesales", "local_minute"]

#: `BarsQuery.interval_s` -> Tradier's timesales interval.
INTERVALS: Mapping[int, str] = MappingProxyType({60: "1min", 300: "5min", 900: "15min"})
#: The exchange clock Tradier's timesales bounds are read in.
NEW_YORK = ZoneInfo("America/New_York")
#: A full session's closing bell, the bound used when the calendar cannot say.
_CLOSE = dt.time(16, 0)


def local_minute(ts: dt.datetime) -> str:
    """An aware instant as Tradier's timesales bound: `YYYY-MM-DD HH:MM`, New York, floored."""
    return ts.astimezone(NEW_YORK).strftime("%Y-%m-%d %H:%M")


def _no_data(symbol: str, detail: str, receipt: Receipt) -> InstrumentStatus:
    return InstrumentStatus(
        symbol=symbol,
        vendor_symbol=symbol,
        state=InstrumentState.NO_DATA,
        detail=detail,
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


class _Bars(_Rest[BarsQuery, Row], abstract=True):
    query_model: ClassVar[type[BaseModel]] = BarsQuery
    path: ClassVar[str]

    @abstractmethod
    def _params(self, query: BarsQuery, symbol: str) -> dict[str, str]:
        """Tradier's request parameters for one symbol of `query`."""

    @override
    async def extract(self, query: BarsQuery, ctx: FetchContext) -> Any:
        bars = []
        for symbol in query.symbols:
            bars.append({"symbol": symbol, "body": await self._get(ctx, self.path, self._params(query, symbol))})
        return {"bars": bars}

    @abstractmethod
    def _rows(self, query: BarsQuery, symbol: str, body: Any, receipt: Receipt) -> list[Bar]:
        """One symbol's bars from Tradier's body, before the range filter."""

    @override
    def transform(self, query: BarsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        out: list[Row] = []
        for item in BarsPayload.model_validate(data).bars:
            rows = [b for b in self._rows(query, item.symbol, item.body, receipt) if query.contains(b.ts_event)]
            out.extend(rows or [_no_data(item.symbol, f"Tradier {self.path} answered no bar in the range", receipt)])
        return out


class TradierHistory(_Bars):
    """`BARS_DAILY`: `GET /markets/history?interval=daily`, split-adjusted session bars.

    `ts_event` is midnight UTC of the session date; `trade_date` carries the session itself.

    Args:
        base_url: the REST root.
        calendar: the exchange's session calendar, which a bar's close (`partial`) is read
            from; None takes every close as 16:00 New York.
    """

    basis: Adjustment | None = Adjustment.SPLIT
    path: ClassVar[str] = "/markets/history"

    def __init__(self, base_url: str = PRODUCTION_URL, *, calendar: SessionCalendar | None = None) -> None:
        super().__init__(base_url)
        self.calendar: SessionCalendar | None = calendar

    def close_at(self, day: dt.date) -> dt.datetime:
        """When `day`'s session closes, aware: the calendar's bell, else 16:00 New York."""
        bells = self.calendar.bells(day) if self.calendar is not None else None
        return bells.close if bells is not None else dt.datetime.combine(day, _CLOSE, NEW_YORK)

    @override
    def transform_query(self, params: Mapping[str, Any]) -> BarsQuery:
        query = BarsQuery.model_validate(dict(params))
        if query.interval_s != DAILY:
            raise refuse("BarsQuery", ("interval_s",), "Tradier history serves session bars here", query.interval_s)
        return query

    @override
    def _params(self, query: BarsQuery, symbol: str) -> dict[str, str]:
        last = query.end_date - dt.timedelta(days=1)
        return {"symbol": symbol, "interval": "daily", "start": query.start_date.isoformat(), "end": last.isoformat()}

    @override
    def _rows(self, query: BarsQuery, symbol: str, body: Any, receipt: Receipt) -> list[Bar]:
        days = HistoryBody.model_validate(body)
        px = Finite(receipt)
        out: list[Bar] = []
        for d in days.history.day if days.history else []:
            if d.close is None or not d.close.is_finite():
                receipt.drop("no_close")
                continue
            close_at = self.close_at(d.date)
            out.append(
                Bar(
                    symbol=symbol,
                    vendor_symbol=symbol,
                    interval_s=DAILY,
                    ts_event=session_start(d.date),
                    trade_date=d.date,
                    adjustment=Adjustment.SPLIT,
                    partial=receipt.received_at < close_at,
                    open=px("open", d.open),
                    high=px("high", d.high),
                    low=px("low", d.low),
                    close=d.close,
                    volume=d.volume,
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        return out


class TradierTimesales(_Bars):
    """`BARS_INTRADAY`: `GET /markets/timesales` at 1, 5 or 15 minutes, as traded.

    Args:
        base_url: the REST root.
        session_filter: `open` = regular session only, `all` = include extended hours.
    """

    basis: Adjustment | None = Adjustment.RAW
    path: ClassVar[str] = "/markets/timesales"

    def __init__(self, base_url: str = PRODUCTION_URL, *, session_filter: Literal["open", "all"] = "open") -> None:
        super().__init__(base_url)
        self.session_filter: Literal["open", "all"] = session_filter

    @override
    def transform_query(self, params: Mapping[str, Any]) -> BarsQuery:
        query = BarsQuery.model_validate(dict(params))
        if query.interval_s not in INTERVALS:
            served = ", ".join(str(s) for s in INTERVALS)
            raise refuse("BarsQuery", ("interval_s",), f"Tradier timesales serves {served} seconds", query.interval_s)
        return query

    @override
    def _params(self, query: BarsQuery, symbol: str) -> dict[str, str]:
        return {
            "symbol": symbol,
            "interval": INTERVALS[query.interval_s],
            "start": local_minute(query.start),
            "end": local_minute(query.end - dt.timedelta(microseconds=1)),
            "session_filter": self.session_filter,
        }

    @override
    def _rows(self, query: BarsQuery, symbol: str, body: Any, receipt: Receipt) -> list[Bar]:
        series = TimesalesBody.model_validate(body)
        px = Finite(receipt)
        length = dt.timedelta(seconds=query.interval_s)
        out: list[Bar] = []
        for b in series.series.data if series.series else []:
            if b.timestamp is None:
                receipt.drop("no_timestamp")
                continue
            ts = dt.datetime.fromtimestamp(b.timestamp, dt.UTC)
            out.append(
                Bar(
                    symbol=symbol,
                    vendor_symbol=symbol,
                    interval_s=query.interval_s,
                    ts_event=ts,
                    adjustment=Adjustment.RAW,
                    partial=ts + length > receipt.received_at,
                    open=px("open", b.open),
                    high=px("high", b.high),
                    low=px("low", b.low),
                    close=px("close", b.close),
                    vwap=px("vwap", b.vwap),
                    volume=b.volume,
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        return out
