"""The SSGA adapter: decoding a real xlsx body, the decompression bound, and the extract path."""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from decimal import Decimal
from typing import Any

import httpx
import openpyxl
import pytest
from pydantic import ValidationError

from market_ports import Capability, DeadSymbol, RetryPolicy, VendorError
from market_ports.adapters.ssga import SSGA, workbook_grid
from market_ports.fetcher import Receipt
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0

PATH = "/library-content/products/fund-data/etfs/us/holdings-daily-us-en-xlu.xlsx"


def _xlsx(rows: list[list[Any]]) -> bytes:
    """A workbook laid out like SSGA's: preamble, blank row, header, holdings, blank row, disclaimer."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "holdings"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SHEET = [
    ["Fund Name:", "Utilities Fund"],
    ["Ticker Symbol:", "XLU"],
    ["Holdings:", "As of 10-Nov-2026"],
    [],
    ["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"],
    ["NEXTERA ENERGY INC", "NEE", "65339F101", "2328915", 13.093418, "-", 35923307, "USD"],
    ["US DOLLAR", "-", "999USDZ92", "-", 0.004721, "-", 1117509.42, "USD"],
    ["A LINE WITH NO WEIGHT", "-", None, None, None, None, None, None],
    ["SHARES UNKNOWN", "ZZZ", None, None, 0.5, "-", "-", "USD"],
    [None, None, None, None, None, None, None, None],
    ["Before investing, read the prospectus.", None, None],
    [dt.datetime(2026, 11, 10, 0, 0)],  # noqa: DTZ001 -- a workbook cell is naive
]


def test_workbook_grid_decodes_cells_exactly_and_trims_the_tail() -> None:
    grid = workbook_grid(_xlsx(SHEET))
    assert grid[3] == [] and grid[9] == []
    assert grid[5][4] == Decimal("13.093418") and grid[5][6] == 35923307
    assert grid[-1] == ["2026-11-10T00:00:00"]


def test_workbook_grid_refuses_what_is_not_a_bounded_xlsx() -> None:
    with pytest.raises(ValueError, match="not an xlsx"):
        workbook_grid(b"<!DOCTYPE html><html>")
    with pytest.raises(ValueError, match="inflates past 1000 bytes"):
        workbook_grid(_xlsx(SHEET), max_inflated=1000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("not-a-workbook.txt", "x")
    with pytest.raises((ValueError, KeyError, zipfile.BadZipFile, OSError)):
        workbook_grid(buf.getvalue())


async def test_extract_downloads_decodes_and_maps_holdings() -> None:
    client, rec = replay_client({("GET", PATH): httpx.Response(200, content=_xlsx(SHEET))})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        rows = await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "xlu"})
    assert [(r.name, r.symbol, r.weight_pct, r.shares) for r in rows] == [
        ("NEXTERA ENERGY INC", "NEE", Decimal("13.093418"), Decimal(35923307)),
        ("US DOLLAR", None, Decimal("0.004721"), Decimal("1117509.42")),
        ("SHARES UNKNOWN", "ZZZ", Decimal("0.5"), None),
    ]
    assert {r.as_of for r in rows} == {dt.date(2026, 11, 10)} and rows[0].sector is None
    assert rec.requests[0].headers["user-agent"] == "Mozilla/5.0"


async def test_an_html_answer_is_a_vendor_error_naming_the_content_type() -> None:
    page = httpx.Response(200, content=b"<html>moved</html>", headers={"content-type": "text/html"})
    client, _ = replay_client({("GET", PATH): page})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(VendorError, match=r"holdings for XLU: ValueError: not an xlsx body \(text/html\)"):
            await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "XLU"})


@pytest.mark.parametrize(
    ("grid", "message"),
    [
        (None, "header"),
        ([["Name", "Ticker", "Weight"]], "As of"),
    ],
)
def test_grids_without_the_frame_of_a_holdings_sheet(grid: Any, message: str) -> None:
    f = SSGA.fetcher(Capability.INDEX_WEIGHTS)
    with pytest.raises(ValueError, match=message):
        f.transform(f.transform_query({"fund": "XLU"}), grid, Receipt("ssga", T0))


def test_a_sheet_without_a_ticker_row_is_refused() -> None:
    f = SSGA.fetcher(Capability.INDEX_WEIGHTS)
    grid = [["As of 1-Feb-2026"], ["Name", "Ticker", "Weight"], ["ABC CORP", "ABC", 1.5]]
    with pytest.raises(ValueError, match="no `Ticker Symbol:` line"):
        f.transform(f.transform_query({"fund": "XLU"}), grid, Receipt("ssga", T0))


def test_a_short_row_reads_its_missing_cells_as_unknown() -> None:
    f = SSGA.fetcher(Capability.INDEX_WEIGHTS)
    grid = [
        ["Ticker Symbol:", "XLU"],
        ["As of 1-Feb-2026"],
        ["Name", "Ticker", "Weight"],
        ["ABC CORP", "ABC", 1.5],
        ["SHORT ROW"],
    ]
    rows = f.transform(f.transform_query({"fund": "XLU"}), grid, Receipt("ssga", T0))
    assert [(r.symbol, r.weight_pct, r.currency) for r in rows] == [("ABC", Decimal("1.5"), None)]


def test_a_blank_row_inside_the_table_is_refused_not_a_silent_cut() -> None:
    f = SSGA.fetcher(Capability.INDEX_WEIGHTS)
    head = [["Ticker Symbol:", "XLU"], ["As of 1-Feb-2026"], ["Name", "Ticker", "Weight"], ["ABC CORP", "ABC", 1.5]]
    with pytest.raises(ValueError, match="a weighted row after the blank row"):
        f.transform(f.transform_query({"fund": "XLU"}), [*head, [], ["DEF CORP", "DEF", 2.5]], Receipt("ssga", T0))
    tail = [*head, [None, None], ["Disclaimer text"], ["2026-02-01T00:00:00"]]
    assert len(f.transform(f.transform_query({"fund": "XLU"}), tail, Receipt("ssga", T0))) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"PK\x03\x04 truncated",  # a zip header and nothing after it
        b"<html>maintenance</html>",
    ],
)
async def test_a_body_openpyxl_cannot_read_is_a_vendor_error(body: bytes) -> None:
    client, _ = replay_client({("GET", PATH): httpx.Response(200, content=body)})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(VendorError, match="holdings for XLU"):
            await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "XLU"})


async def test_a_corrupt_zip_member_is_a_vendor_error() -> None:
    good = _xlsx(SHEET)
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good)) as src, zipfile.ZipFile(buf, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            dst.writestr(info, b"<not xml" if info.filename.endswith("sheet1.xml") else data)
    client, _ = replay_client({("GET", PATH): httpx.Response(200, content=buf.getvalue())})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(VendorError, match="holdings for XLU"):
            await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "XLU"})


async def test_a_fund_ssga_does_not_publish_is_a_dead_symbol_and_an_off_host_redirect_is_refused() -> None:
    client, _ = replay_client({})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(DeadSymbol, match="no holdings file for XLU"):
            await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "XLU"})
    moved = httpx.Response(301, headers={"Location": "https://ssga.example/x.xlsx"})
    client, rec = replay_client({("GET", PATH): moved})
    async with SSGA.bind(client=client, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(VendorError, match="off the allowed https hosts"):
            await bound.fetch(Capability.INDEX_WEIGHTS, {"fund": "XLU"})
    assert len(rec.requests) == 1


def test_a_fund_ticker_is_letters_only() -> None:
    with pytest.raises(ValidationError, match="letters only"):
        SSGA.fetcher(Capability.INDEX_WEIGHTS).transform_query({"fund": "XL.U"})
