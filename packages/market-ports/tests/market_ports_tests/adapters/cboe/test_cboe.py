"""The Cboe adapter's extract path: one file per symbol, a pinned redirect, a missing file, the half-open range."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from market_ports import BarsQuery, Capability, InstrumentState, RetryPolicy, Unverified, VendorError
from market_ports.adapters.cboe import CBOE
from market_ports.fetcher import Receipt
from market_ports.models import Adjustment
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0

PATH = "/api/global/us_indices/daily_prices/"
CSV = "DATE,OPEN,HIGH,LOW,CLOSE\n11/05/2026,20.1,21,19,20.5\n11/06/2026,27.68,27.76,23.47,25.64\n"
Q = BarsQuery.daily(["VIX"], dt.date(2026, 11, 6), dt.date(2026, 11, 7))


def _bound(routes: dict[tuple[str, str], httpx.Response]) -> tuple[object, object]:
    client, rec = replay_client(routes)
    return CBOE.bind(client=client, retry=RetryPolicy(attempts=1)), rec


async def test_each_symbol_is_one_file_raw_basis_and_a_listed_redirect_is_followed() -> None:
    bound, rec = _bound(
        {
            ("GET", f"{PATH}VIX_History.csv"): httpx.Response(
                307, headers={"Location": "https://cdn.cboe.com/VIX.csv"}
            ),
            ("GET", "/VIX.csv"): httpx.Response(200, text=CSV),
            ("GET", f"{PATH}VVIX_History.csv"): httpx.Response(200, text="DATE,VVIX\n11/06/2026,121.94\n\n"),
        }
    )
    q = BarsQuery.daily(["vix", "VVIX", "VIX"], dt.date(2026, 11, 6), dt.date(2026, 11, 7))
    async with bound:  # type: ignore[attr-defined]
        rows = await bound.fetch(Capability.BARS_DAILY, q.model_dump())  # type: ignore[attr-defined]
    assert [(r.symbol, r.open, r.close, r.adjustment) for r in rows] == [
        ("VIX", Decimal("27.68"), Decimal("25.64"), Adjustment.RAW),
        ("VVIX", None, Decimal("121.94"), Adjustment.RAW),
    ]
    assert len(rec.requests) == 3  # type: ignore[attr-defined]
    assert CBOE.bind().basis(Capability.BARS_DAILY) is Adjustment.RAW


async def test_a_redirect_off_cboe_s_hosts_is_refused_before_a_second_request() -> None:
    bound, rec = _bound(
        {("GET", f"{PATH}VIX_History.csv"): httpx.Response(302, headers={"Location": "https://cdn.evil.invalid/x"})}
    )
    with pytest.raises(VendorError, match="off the allowed https hosts"):
        await bound.fetch(Capability.BARS_DAILY, Q.model_dump())  # type: ignore[attr-defined]
    assert len(rec.requests) == 1  # type: ignore[attr-defined]


DENIED = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>'
)
ZZZQ = BarsQuery.daily(["ZZZQ"], dt.date(2026, 11, 6), dt.date(2026, 11, 7))


#: The two answers Cboe's CDN gives a file it does not serve; neither is evidence on its own.
MISSING = pytest.mark.parametrize(
    "missing", [httpx.Response(403, text=DENIED), httpx.Response(404)], ids=["access-denied", "404"]
)


@MISSING
@pytest.mark.parametrize(
    ("reference", "found"),
    [(httpx.Response(200), True), (httpx.Response(404), False), (httpx.Response(403, text=DENIED), False)],
    ids=["reference-answers", "reference-404", "reference-403"],
)
async def test_a_missing_file_is_not_found_only_when_the_cdn_answers_its_reference_file(
    missing: httpx.Response, reference: httpx.Response, found: bool
) -> None:
    bound, rec = _bound(
        {
            ("GET", f"{PATH}ZZZQ_History.csv"): missing,
            ("HEAD", f"{PATH}VIX_History.csv"): reference,
        }
    )
    if found:
        (status,) = await bound.fetch(Capability.BARS_DAILY, ZZZQ.model_dump())  # type: ignore[attr-defined]
        assert status.state is InstrumentState.NOT_FOUND
    else:
        with pytest.raises(Unverified, match="ZZZQ and its reference file alike"):
            await bound.fetch(Capability.BARS_DAILY, ZZZQ.model_dump())  # type: ignore[attr-defined]
    assert [r.method for r in rec.requests] == ["GET", "HEAD"]  # type: ignore[attr-defined]


@MISSING
async def test_a_missing_file_beside_a_served_file_is_not_found_without_asking_the_reference(
    missing: httpx.Response,
) -> None:
    bound, rec = _bound(
        {
            ("GET", f"{PATH}ZZZQ_History.csv"): missing,
            ("GET", f"{PATH}VIX_History.csv"): httpx.Response(200, text=CSV),
        }
    )
    q = BarsQuery.daily(["ZZZQ", "VIX"], dt.date(2026, 11, 6), dt.date(2026, 11, 7))
    rows = await bound.fetch(Capability.BARS_DAILY, q.model_dump())  # type: ignore[attr-defined]
    assert [type(r).__name__ for r in rows] == ["InstrumentStatus", "Bar"]
    assert [r.method for r in rec.requests] == ["GET", "GET"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "reference", [httpx.Response(403, text=DENIED), httpx.Response(503)], ids=["refused-too", "cdn-down"]
)
async def test_every_file_refused_and_the_reference_too_is_blind_not_dead(reference: httpx.Response) -> None:
    """A bucket-policy flip answers every file 403 AccessDenied: never "every index is dead"."""
    bound, _ = _bound(
        {
            ("GET", f"{PATH}ZZZQ_History.csv"): httpx.Response(403, text=DENIED),
            ("GET", f"{PATH}VIX9D_History.csv"): httpx.Response(403, text=DENIED),
            ("HEAD", f"{PATH}VIX_History.csv"): reference,
        }
    )
    q = BarsQuery.daily(["ZZZQ", "VIX9D"], dt.date(2026, 11, 6), dt.date(2026, 11, 7))
    with pytest.raises(Unverified, match="ZZZQ, VIX9D and its reference file alike"):
        await bound.fetch(Capability.BARS_DAILY, q.model_dump())  # type: ignore[attr-defined]


async def test_a_403_that_is_not_access_denied_is_a_vendor_error() -> None:
    bound, _ = _bound({("GET", f"{PATH}VIX_History.csv"): httpx.Response(403, text="<html>blocked</html>")})
    with pytest.raises(VendorError, match="HTTP 403"):
        await bound.fetch(Capability.BARS_DAILY, Q.model_dump())  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("params", "match"),
    [
        (
            {"symbols": ["BRK/B"], "start": "2026-11-06T00:00:00Z", "end": "2026-11-07T00:00:00Z", "interval_s": 86400},
            "letters and digits",
        ),
        (
            {"symbols": ["VIX"], "start": "2026-11-06T14:30:00Z", "end": "2026-11-06T15:30:00Z", "interval_s": 60},
            "session bars only",
        ),
    ],
)
def test_a_query_the_files_cannot_answer_is_refused(params: dict[str, object], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        CBOE.fetcher(Capability.BARS_DAILY).transform_query(params)


def test_the_range_is_half_open() -> None:
    f = CBOE.fetcher(Capability.BARS_DAILY)
    rows = f.transform(
        BarsQuery.daily(["VIX"], dt.date(2026, 11, 5), dt.date(2026, 11, 6)), {"VIX": CSV}, Receipt("c", T0)
    )
    assert [r.trade_date for r in rows] == [dt.date(2026, 11, 5)]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (["not", "a", "mapping"], "not a mapping"),
        ({}, "no file"),
        ({"VIX": 3}, "not text"),
        ({"VIX": "\n\n"}, "empty file"),
    ],
)
def test_payload_shapes_that_are_not_files(payload: object, message: str) -> None:
    f = CBOE.fetcher(Capability.BARS_DAILY)
    with pytest.raises(ValueError, match=message):
        f.transform(Q, payload, Receipt("cboe", T0))


def test_a_short_row_reads_its_missing_cells_as_unknown() -> None:
    f = CBOE.fetcher(Capability.BARS_DAILY)
    (bar,) = f.transform(Q, {"VIX": "DATE,OPEN,CLOSE\n2026-11-06,27.68\n"}, Receipt("cboe", T0))
    assert (bar.open, bar.close, bar.trade_date.isoformat()) == (Decimal("27.68"), None, "2026-11-06")
