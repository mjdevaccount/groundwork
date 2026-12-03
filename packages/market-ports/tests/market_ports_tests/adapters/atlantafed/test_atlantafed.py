"""The Atlanta Fed tracker adapter: the extract path, a moved workbook, the decoder, the row model."""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from market_ports import (
    Capability,
    Hooks,
    ProviderMisconfigured,
    RateBucket,
    RateDistribution,
    Receipt,
    RetryPolicy,
    VendorError,
)
from market_ports.adapters import _xlsx
from market_ports.adapters.atlantafed import (
    COLUMNS,
    PAGE,
    WORKBOOK_URL,
    AtlantaFedTracker,
    atlantafed_provider,
    discover_workbook,
)
from market_ports.hooks import AttemptFailedEvent
from market_ports.testing import replay_client

openpyxl = pytest.importorskip("openpyxl")

WORKBOOK_PATH = httpx.URL(WORKBOOK_URL).path
PAGE_PATH = httpx.URL(PAGE).path
MOVED_PATH = "/-/media/new-home/mpt_histdata.xlsx"
NOW = dt.datetime(2026, 12, 2, 23, 0, tzinfo=dt.UTC)

ROWS = [
    ["2026-11-30", dt.date(2026, 12, 16), "375bps - 400bps", "Rate: mean", " 428.73"],
    ["2026-11-30", dt.date(2026, 12, 16), "375bps - 400bps", "Prob: cut", "  0.93"],
    ["2026-11-30", dt.date(2026, 12, 16), "375bps - 400bps", "Prob: hike", " 98.22"],
    ["2026-11-30", dt.date(2026, 12, 16), "375bps - 400bps", "Prob: 425bps - 450bps", " 60.00"],
    ["2026-11-30", dt.date(2026, 12, 16), "375bps - 400bps", "Prob: 400bps - 425bps", " 40.00"],
    ["2026-12-01", dt.date(2026, 12, 16), "375bps - 400bps", "Rate: mean", " 429.00"],
    ["2026-10-01", dt.date(2026, 12, 16), "375bps - 400bps", "Rate: mean", " 300.00"],
]


def _workbook(rows: list[list[object]], *, dimension: str | None = "A1") -> bytes:
    """A tracker-shaped workbook; `dimension` overwrites the DATA sheet's declared dimension."""
    wb = openpyxl.Workbook()
    wb.active.title = "LICENSE"
    ws = wb.create_sheet("DATA")
    ws.append(list(COLUMNS))
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    if dimension is None:
        return buf.getvalue()
    src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            body = src.read(info.filename)
            if info.filename == "xl/worksheets/sheet2.xml":
                body = re.sub(rb'<dimension ref="[^"]*"/>', b'<dimension ref="' + dimension.encode() + b'"/>', body)
            dst.writestr(info, body)
    return out.getvalue()


class _Unmetered:
    async def acquire(self, weight: int = 1) -> float:
        return 0.0

    def observe(self, event: object) -> None:
        pass


def _bound(routes: dict[tuple[str, str], object], hooks: Hooks | None = None) -> object:
    client, _ = replay_client(routes)
    return atlantafed_provider().bind(
        client=client, retry=RetryPolicy(attempts=1), budget=_Unmetered(), hooks=hooks or Hooks()
    )


def _xlsx_response(content: bytes) -> httpx.Response:
    return httpx.Response(200, content=content)


def _html(text: str) -> httpx.Response:
    return httpx.Response(200, content=text.encode(), headers={"Content-Type": "text/html"})


async def test_extract_reads_the_data_sheet_and_keeps_the_query_window() -> None:
    bound = _bound({("GET", WORKBOOK_PATH): _xlsx_response(_workbook(ROWS))})
    async with bound:  # type: ignore[attr-defined]
        q = {"start": "2026-11-30", "end": "2026-12-02"}
        first, second = await bound.fetch(Capability.RATE_PROBABILITIES, q)  # type: ignore[attr-defined]
    assert isinstance(first, RateDistribution)
    assert (first.observed, first.window_start) == (dt.date(2026, 11, 30), dt.date(2026, 12, 16))
    assert (first.target_low_bps, first.target_high_bps) == (375, 400)
    assert (first.rate_mean_bps, first.prob_below_pct, first.prob_above_pct) == (
        Decimal("428.73"),
        Decimal("0.93"),
        Decimal("98.22"),
    )
    assert [(b.low_bps, b.high_bps, b.prob_pct) for b in first.buckets] == [
        (400, 425, Decimal("40.00")),
        (425, 450, Decimal("60.00")),
    ]
    assert first.prob_within_pct == Decimal("0.85")
    assert first.modal == RateBucket(low_bps=425, high_bps=450, prob_pct=Decimal("60.00"))
    assert second.observed == dt.date(2026, 12, 1) and second.buckets == () and second.modal is None
    assert second.prob_within_pct is None


async def test_a_moved_workbook_is_found_from_the_tracker_page_and_counted() -> None:
    events: list[AttemptFailedEvent] = []
    page = f'<a class="x" href="{MOVED_PATH}">History</a>'
    bound = _bound(
        {
            ("GET", WORKBOOK_PATH): _html("<html>404 Page - Not Found</html>"),
            ("GET", PAGE_PATH): _html(page),
            ("GET", MOVED_PATH): _xlsx_response(_workbook(ROWS)),
        },
        Hooks(on_attempt_failed=events.append),
    )
    async with bound:  # type: ignore[attr-defined]
        rows = await bound.fetch(Capability.RATE_PROBABILITIES, {"start": "2026-12-01", "end": "2026-12-02"})  # type: ignore[attr-defined]
    assert [r.observed for r in rows] == [dt.date(2026, 12, 1)]
    assert events == [AttemptFailedEvent("atlantafed", 1, 200, "WorkbookMoved")]


@pytest.mark.parametrize(
    ("page", "says"),
    [("<html>no link</html>", "links no mpt_histdata.xlsx"), (f'href="{WORKBOOK_PATH}"', "links https")],
)
async def test_a_soft_404_with_nothing_better_on_the_page_is_a_vendor_error(page: str, says: str) -> None:
    bound = _bound({("GET", WORKBOOK_PATH): _html("<html>404</html>"), ("GET", PAGE_PATH): _html(page)})
    async with bound:  # type: ignore[attr-defined]
        with pytest.raises(VendorError, match=says):
            await bound.fetch(Capability.RATE_PROBABILITIES, {"start": "2026-12-01", "end": "2026-12-02"})  # type: ignore[attr-defined]


async def test_a_zip_that_is_not_the_tracker_workbook_is_a_vendor_error() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "not a workbook")
    bound = _bound({("GET", WORKBOOK_PATH): _xlsx_response(buf.getvalue())})
    async with bound:  # type: ignore[attr-defined]
        with pytest.raises(VendorError, match="the tracker workbook"):
            await bound.fetch(Capability.RATE_PROBABILITIES, {"start": "2026-12-01", "end": "2026-12-02"})  # type: ignore[attr-defined]


def test_the_decoder_reads_every_row_whatever_dimension_the_sheet_declares() -> None:
    content = _workbook(ROWS, dimension="A1")
    grid = _xlsx.workbook_grid(content, extra="atlantafed", sheet="DATA")
    assert len(grid) == len(ROWS) + 1
    with pytest.raises(ValueError, match="no sheet 'NOPE'"):
        _xlsx.workbook_grid(content, extra="atlantafed", sheet="NOPE")
    kept = _xlsx.workbook_grid(content, extra="atlantafed", sheet="DATA", keep=lambda c: c[0] == "2026-12-01")
    assert [r[0] for r in kept] == ["2026-12-01"]


@pytest.mark.parametrize(
    ("html", "found"),
    [
        (f'<a href="{MOVED_PATH}">', f"https://www.atlantafed.org{MOVED_PATH}"),
        ('<a HREF="https://www.atlantafed.org/x/mpt_histdata.xlsx">', "https://www.atlantafed.org/x/mpt_histdata.xlsx"),
        ('<a href="https://elsewhere.example/x/mpt_histdata.xlsx">', None),
        ('<a href="//elsewhere.example/x/mpt_histdata.xlsx">', None),
        ("<p>nothing</p>", None),
    ],
)
def test_discover_workbook_stays_on_the_vendor_host(html: str, found: str | None) -> None:
    assert discover_workbook(html) == found


@pytest.mark.parametrize("url", ["http://www.atlantafed.org/x.xlsx", "https://elsewhere.example/x.xlsx"])
def test_the_workbook_url_must_be_https_on_the_vendor_host(url: str) -> None:
    with pytest.raises(ProviderMisconfigured):
        AtlantaFedTracker(workbook_url=url)


def test_a_distribution_refuses_half_a_target_range_and_unordered_buckets() -> None:
    base = {"observed": "2026-12-01", "window_start": "2026-12-16", "source": "t", "ts_recv": NOW}
    with pytest.raises(ValidationError, match="both set or both None"):
        RateDistribution.model_validate(base | {"target_low_bps": 375})
    b1 = {"low_bps": 400, "high_bps": 425, "prob_pct": "1"}
    b0 = {"low_bps": 375, "high_bps": 400, "prob_pct": "1"}
    with pytest.raises(ValidationError, match="ordered by low_bps"):
        RateDistribution.model_validate(base | {"buckets": [b1, b0]})
    with pytest.raises(ValidationError, match="reversed"):
        RateBucket(low_bps=425, high_bps=400, prob_pct=Decimal(1))
    tie = RateDistribution.model_validate(base | {"buckets": [b0, b1]})
    assert tie.modal is not None and tie.modal.low_bps == 375


HEAD = list(COLUMNS)
WIN = "2026-12-16"


def _transform(
    rows: list[list[object]], start: str = "2026-12-01", end: str = "2026-12-02"
) -> tuple[list[RateDistribution], dict[str, int]]:
    fetcher = AtlantaFedTracker()
    receipt = Receipt("atlantafed", NOW)
    q = fetcher.transform_query({"start": start, "end": end})
    return list(fetcher.transform(q, {"url": WORKBOOK_URL, "rows": [HEAD, *rows]}, receipt)), receipt.dropped


def test_excel_serial_dates_and_rows_outside_the_window() -> None:
    serial = (dt.date(2026, 12, 1) - dt.date(1899, 12, 30)).days
    rows, dropped = _transform(
        [
            [serial, Decimal(serial + 15), "", "Prob: 400bps - 425bps", ""],
            ["2026-11-30", WIN, "", "Rate: mean", "1"],
        ]
    )
    (only,) = rows
    assert (only.observed, only.window_start, only.target_low_bps, only.buckets) == (
        dt.date(2026, 12, 1),
        dt.date(2026, 12, 16),
        None,
        (),
    )
    assert dropped == {"blank_bucket": 1}


@pytest.mark.parametrize(
    ("rows", "says"),
    [
        ([[None, WIN, "", "Rate: mean", "1"]], "not a date"),
        ([["2026-12-01", "soon", "", "Rate: mean", "1"]], "not a date"),
        ([["2026-12-01", WIN, "a range", "Rate: mean", "1"]], "not a bps range"),
        (
            [["2026-12-01", WIN, "", "Prob: 0bps - 25bps", "1"], ["2026-12-01", WIN, "", "Prob: 0bps - 25bps", "2"]],
            "two values",
        ),
    ],
)
def test_transform_drift(rows: list[list[object]], says: str) -> None:
    with pytest.raises(ValidationError, match=says):
        _transform(rows)


def test_a_payload_with_no_rows_is_drift() -> None:
    fetcher = AtlantaFedTracker()
    q = fetcher.transform_query({"start": "2026-12-01", "end": "2026-12-02"})
    for data in ({"rows": []}, [], {"url": WORKBOOK_URL}):
        with pytest.raises(ValidationError, match="no rows"):
            fetcher.transform(q, data, Receipt("atlantafed", NOW))
