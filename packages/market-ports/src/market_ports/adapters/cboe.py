"""Cboe index history adapter: the daily-prices CSV files (`BARS_DAILY`, basis RAW).

Cboe publishes each index's full daily history as one CSV, keyless:

    https://cdn-api.cboe.com/api/global/us_indices/daily_prices/<SYMBOL>_History.csv

Most files are `DATE,OPEN,HIGH,LOW,CLOSE`; some carry one value column named after the index
(`DATE,<SYMBOL>`), which becomes `close` with the other prices None. Dates are `MM/DD/YYYY`.
A redirect is followed only to a Cboe CDN host over https (`REDIRECT_HOSTS`); anywhere else is a
`VendorError` before a second request. A file is the whole history (decades of rows), so the
common `BarsQuery` range `[start, end)` filters it locally. An index level is never adjusted:
every bar is `Adjustment.RAW`.

Each session bar's `ts_event` is 00:00 UTC on its date (`trade_date` is the key); a blank cell
is None, a non-number fails the contract. A query for intraday bars is refused (QUERY), never
answered with sessions. Library checked: none needed beyond the stdlib `csv`.

A missing file: Cboe's CDN (S3 behind CloudFront) answers a file name it does not hold with 403
`AccessDenied`, the same answer a bucket-policy change would give for EVERY file; a 404 (a
listable bucket, a moved path, a misrouted CDN) is no better evidence on its own. So either is
`not_found` only with evidence the CDN is serving: another file in the same call came back, or,
when every file asked for was missing, a HEAD of `REFERENCE_FILE` answers. Without it the call is
`Unverified` (blind), never "every index is dead". Each `not_found` is an `InstrumentStatus`, so a
chain asks the next tier for that symbol alone.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar, override

import httpx
from pydantic import BaseModel, field_validator

from market_ports.adapters._util import dec, drift, refuse, session_start
from market_ports.capabilities import Capability
from market_ports.errors import Unverified, VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext
from market_ports.models import Adjustment, Bar, InstrumentState, InstrumentStatus, Row
from market_ports.provider import Provider
from market_ports.queries import DAILY, BarsQuery
from market_ports.registry import hookimpl

__all__ = ["BASE", "CBOE", "REDIRECT_HOSTS", "REFERENCE_FILE", "CboeHistory", "register_providers"]

BASE = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/"

#: A file Cboe has published for decades. When every file a call asked for is refused, a HEAD of
#: this one tells "no such files" (it answers) from "the CDN refuses everything" (it does not).
REFERENCE_FILE = f"{BASE}VIX_History.csv"

#: The hosts a Cboe file may redirect to (https only).
REDIRECT_HOSTS = frozenset({"cdn-api.cboe.com", "cdn.cboe.com", "www.cboe.com"})

#: A Cboe index symbol is a path segment of the file URL: letters and digits only.
_PATH_SAFE = re.compile(r"^[A-Z0-9]{1,12}$")


class _Day(BaseModel):
    date: dt.date
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None

    @field_validator("date", mode="before")
    @classmethod
    def _us_date(cls, v: Any) -> Any:
        if isinstance(v, str) and "/" in v:
            return dt.datetime.strptime(v.strip(), "%m/%d/%Y").date()  # noqa: DTZ007 -- a calendar date, no instant
        return v

    @field_validator("open", "high", "low", "close", mode="before")
    @classmethod
    def _number(cls, v: Any) -> Decimal | None:
        return dec(v)


def _columns(header: list[str], path: tuple[str | int, ...]) -> dict[str, int]:
    names = [h.strip().upper() for h in header]
    if "DATE" not in names:
        raise drift((*path, "header"), f"no DATE column in {names[:6]}")
    cols = {k.lower(): names.index(k) for k in ("DATE", "OPEN", "HIGH", "LOW", "CLOSE") if k in names}
    if "close" not in cols:
        values = [i for i, n in enumerate(names) if n != "DATE"]
        if len(values) != 1:
            raise drift((*path, "header"), f"no CLOSE column and not one value column: {names[:6]}")
        cols["close"] = values[0]
    return cols


def _access_denied(exc: VendorError) -> bool:
    """The CDN's 403 `AccessDenied`: a file it does not hold, OR a policy refusing every file."""
    cause = exc.__cause__
    if exc.status != 403 or not isinstance(cause, httpx.HTTPStatusError):
        return False
    return "<Code>AccessDenied</Code>" in cause.response.text


async def _cdn_serves(ctx: FetchContext) -> bool:
    """Whether the CDN answers a HEAD of `REFERENCE_FILE` (evidence its 403s mean "no such file")."""
    try:
        await ctx.request("HEAD", REFERENCE_FILE)
    except VendorError:
        return False
    return True


def _not_found(symbol: str, receipt: Receipt) -> InstrumentStatus:
    return InstrumentStatus(
        symbol=symbol,
        vendor_symbol=symbol,
        state=InstrumentState.NOT_FOUND,
        detail="Cboe publishes no history file for the symbol",
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


class CboeHistory(Fetcher[BarsQuery, Row]):
    """The `<SYMBOL>_History.csv` files (`BARS_DAILY`): session bars, never adjusted."""

    query_model: ClassVar[type[BaseModel]] = BarsQuery
    basis: Adjustment | None = Adjustment.RAW

    @override
    def transform_query(self, params: Mapping[str, Any]) -> BarsQuery:
        query = BarsQuery.model_validate(dict(params))
        if query.interval_s != DAILY:
            raise refuse("BarsQuery", ("interval_s",), "Cboe's files hold session bars only", query.interval_s)
        for s in query.symbols:
            if not _PATH_SAFE.match(s):
                raise refuse("BarsQuery", ("symbols",), "a Cboe index symbol is letters and digits only", s)
        return query

    @override
    async def extract(self, query: BarsQuery, ctx: FetchContext) -> Any:
        files: dict[str, str | None] = {}
        for symbol in query.symbols:
            try:
                response = await ctx.request("GET", f"{BASE}{symbol}_History.csv")
            except VendorError as exc:
                if exc.status != 404 and not _access_denied(exc):
                    raise
                files[symbol] = None  # missing, IF the CDN is shown to be serving (below)
                continue
            files[symbol] = response.text
        missing = [s for s, text in files.items() if text is None]
        if missing and len(missing) == len(files) and not await _cdn_serves(ctx):
            names = ", ".join(missing)
            raise Unverified(
                ctx.provider, f"Cboe's CDN did not serve {names} and its reference file alike: not evidence of absence"
            )
        return files

    @override
    def transform(self, query: BarsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        if not isinstance(data, Mapping):
            raise drift((), "payload is not a mapping of symbol to CSV text")
        out: list[Row] = []
        for symbol in query.symbols:
            if symbol not in data:
                raise drift((symbol,), "no file for the symbol")
            text = data[symbol]
            if text is None:
                out.append(_not_found(symbol, receipt))
                continue
            if not isinstance(text, str):
                raise drift((symbol,), "a file that is not text")
            rows = [r for r in csv.reader(io.StringIO(text)) if r]
            if not rows:
                raise drift((symbol,), "empty file")
            cols = _columns(rows[0], (symbol,))
            for line in rows[1:]:
                day = _Day.model_validate({k: line[i] if i < len(line) else None for k, i in cols.items()})
                ts = session_start(day.date)
                if not query.contains(ts):
                    continue
                out.append(
                    Bar(
                        symbol=symbol,
                        vendor_symbol=symbol,
                        interval_s=DAILY,
                        ts_event=ts,
                        trade_date=day.date,
                        adjustment=Adjustment.RAW,
                        open=day.open,
                        high=day.high,
                        low=day.low,
                        close=day.close,
                        source=receipt.source,
                        ts_recv=receipt.received_at,
                    )
                )
        return out


CBOE = Provider(
    name="cboe",
    has={Capability.BARS_DAILY: CboeHistory()},
    redirect_hosts=REDIRECT_HOSTS,
    description="Cboe index daily history CSV files (VIX family and other Cboe indexes), no key",
)


@hookimpl
def register_providers(register: Any) -> None:
    """Register `CBOE`."""
    register(CBOE)
