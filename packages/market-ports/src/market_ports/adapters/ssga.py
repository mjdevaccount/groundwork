"""SSGA fund-holdings adapter: a SPDR fund's daily holdings workbook (`INDEX_WEIGHTS`).

SSGA publishes each fund's holdings as a small xlsx, refreshed daily, keyless:

    https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-<fund>.xlsx

The sheet: a preamble (`Fund Name:`, `Ticker Symbol:`, `Holdings: As of DD-Mon-YYYY`), a header row
(`Name, Ticker, Identifier, SEDOL, Weight, Sector, Shares Held, Local Currency`), one row per
holding, a blank row, then disclaimers. Weight is in percent (0-100). Cash, money-market and
futures lines are holdings too (`symbol` None where the ticker is `-`); filtering them is the
consumer's call.

What is NOT a holdings sheet is refused, never half-read: a workbook with no `Ticker Symbol:`
line, or one naming another fund, is a contract violation; so is a weighted row AFTER the blank
row that ends the table (a table split by a stray blank row would otherwise lose its tail). A
fund SSGA publishes no file for (404) is `DeadSymbol`. A redirect is followed only to
`www.ssga.com` over https.

`extract` decodes the workbook (openpyxl, the `ssga` extra) into a plain grid of cell values, so
`transform` is pure and the contract kit replays recorded grids. A body that is not a zip, or a
zip that would inflate past 64 MiB, is refused before openpyxl opens it; any body openpyxl
cannot read is a `VendorError` naming its content type. Library checked: openpyxl (the standard
xlsx reader; read-only mode streams rows).
"""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, override

from pydantic import BaseModel

from market_ports.adapters._util import dec, drift, refuse, require_extra
from market_ports.capabilities import Capability
from market_ports.errors import DeadSymbol, VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext
from market_ports.models import FundHolding
from market_ports.provider import Provider
from market_ports.queries import WeightsQuery
from market_ports.registry import hookimpl

__all__ = ["HOST", "SSGA", "URL", "SsgaHoldings", "register_providers", "workbook_grid"]

HOST = "www.ssga.com"
URL = f"https://{HOST}/library-content/products/fund-data/etfs/us/holdings-daily-us-en-{{fund}}.xlsx"
MAX_INFLATED = 64 * 1024 * 1024
_ASOF = re.compile(r"As of (\d{1,2})-([A-Za-z]{3})-(\d{4})")
_MONTHS = {
    m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)
}
_BLANK = ("", "-")

#: A fund ticker is a path segment of the URL: letters only.
_FUND = re.compile(r"^[A-Z]{1,6}$")


def _plain(value: Any) -> Any:
    if isinstance(value, float):
        return dec(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def workbook_grid(content: bytes, *, max_inflated: int = MAX_INFLATED) -> list[list[Any]]:
    """The first sheet of an xlsx as rows of plain values (floats as exact decimals).

    Trailing empty cells and rows are dropped; an empty row inside the sheet stays as `[]`.

    Raises:
        ValueError: not an xlsx (zip) body, or it would inflate past `max_inflated` bytes.
        ImportError: the `ssga` extra is not installed.
    """
    if not content.startswith(b"PK"):
        raise ValueError("not an xlsx body")
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        if sum(i.file_size for i in z.infolist()) > max_inflated:
            raise ValueError(f"xlsx inflates past {max_inflated} bytes")
    openpyxl = require_extra("openpyxl", "ssga")
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = wb.worksheets[0]
        grid: list[list[Any]] = []
        for row in sheet.iter_rows(values_only=True):
            cells = [_plain(v) for v in row]
            while cells and cells[-1] is None:
                cells.pop()
            grid.append(cells)
    finally:
        wb.close()
    while grid and not grid[-1]:
        grid.pop()
    return grid


def _text(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return None if s in _BLANK else s


def _as_of(grid: list[list[Any]], header_at: int) -> dt.date | None:
    for row in grid[:header_at]:
        for cell in row:
            m = _ASOF.search(cell) if isinstance(cell, str) else None
            if m and m.group(2).lower() in _MONTHS:
                return dt.date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    return None


def _fund_ticker(grid: list[list[Any]], header_at: int) -> str | None:
    for row in grid[:header_at]:
        if len(row) > 1 and isinstance(row[0], str) and row[0].strip().lower().startswith("ticker symbol"):
            return _text(row[1])
    return None


class SsgaHoldings(Fetcher[WeightsQuery, FundHolding]):
    """The daily holdings workbook (`INDEX_WEIGHTS`)."""

    query_model: ClassVar[type[BaseModel]] = WeightsQuery

    @override
    def transform_query(self, params: Mapping[str, Any]) -> WeightsQuery:
        query = WeightsQuery.model_validate(dict(params))
        if not _FUND.match(query.fund):
            raise refuse("WeightsQuery", ("fund",), "an SSGA fund ticker is letters only", query.fund)
        return query

    @override
    async def extract(self, query: WeightsQuery, ctx: FetchContext) -> Any:
        url = URL.format(fund=query.fund.lower())
        try:
            response = await ctx.request("GET", url, headers={"User-Agent": "Mozilla/5.0"})
        except VendorError as exc:
            if exc.status == 404:
                detail = f"SSGA publishes no holdings file for {query.fund}"
                raise DeadSymbol(ctx.provider, query.fund, detail, 404) from exc
            raise
        try:
            return workbook_grid(response.content)
        except ImportError:
            raise
        except Exception as exc:
            ctype = response.headers.get("content-type", "?")
            what = f"holdings for {query.fund}: {type(exc).__name__}: {exc} ({ctype})"
            raise VendorError(ctx.provider, what, response.status_code) from exc

    @override
    def transform(self, query: WeightsQuery, data: Any, receipt: Receipt) -> Sequence[FundHolding]:
        grid: list[list[Any]] = [list(r) for r in data] if isinstance(data, list) else []
        header_at = next(
            (i for i, r in enumerate(grid) if r and r[0] == "Name" and "Ticker" in r and "Weight" in r), None
        )
        if header_at is None:
            raise drift(("header",), "no `Name, Ticker, ..., Weight` header row")
        as_of = _as_of(grid, header_at)
        if as_of is None:
            raise drift(("as_of",), "no `As of DD-Mon-YYYY` line above the header")
        ticker = _fund_ticker(grid, header_at)
        if ticker is None:
            raise drift(("ticker_symbol",), "no `Ticker Symbol:` line above the header")
        if ticker.upper() != query.fund:
            raise drift(("ticker_symbol",), f"workbook is for {ticker}, not {query.fund}")
        col = {str(name).strip(): i for i, name in enumerate(grid[header_at]) if name is not None}

        def cell(row: list[Any], name: str) -> Any:
            i = col.get(name)
            return row[i] if i is not None and i < len(row) else None

        out: list[FundHolding] = []
        ended = False
        for i, row in enumerate(grid[header_at + 1 :], start=header_at + 1):
            if all(c is None for c in row):
                ended = True  # the blank row before the disclaimers
                continue
            raw = cell(row, "Weight")
            if ended:
                if not isinstance(raw, str) and dec(raw) is not None:
                    raise drift((i, "Weight"), "a weighted row after the blank row that ends the holdings")
                continue
            if isinstance(raw, str) and _text(raw) is not None:
                raise drift((i, "Weight"), "a holding's weight is not a number")
            weight = None if isinstance(raw, str) else dec(raw)
            if weight is None:
                continue  # a line with no weight is not a holding
            shares = cell(row, "Shares Held")
            out.append(
                FundHolding(
                    fund=query.fund,
                    as_of=as_of,
                    name=_text(cell(row, "Name")),
                    symbol=_text(cell(row, "Ticker")),
                    identifier=_text(cell(row, "Identifier")),
                    sedol=_text(cell(row, "SEDOL")),
                    weight_pct=weight,
                    shares=None if isinstance(shares, str) else dec(shares),
                    sector=_text(cell(row, "Sector")),
                    currency=_text(cell(row, "Local Currency")),
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        return out


SSGA = Provider(
    name="ssga",
    has={Capability.INDEX_WEIGHTS: SsgaHoldings()},
    redirect_hosts=frozenset({HOST}),
    description="SSGA SPDR daily fund holdings workbooks, no key",
)


@hookimpl
def register_providers(register: Any) -> None:
    """Register `SSGA`."""
    register(SSGA)
