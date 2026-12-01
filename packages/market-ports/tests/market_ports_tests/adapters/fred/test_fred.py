"""The FRED adapters' extract paths over a replayed transport: paging, the key, units, vintages, the graph CSV."""

from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from market_ports import (
    AllTiersFailed,
    Capability,
    ContractViolation,
    FailureReason,
    FallbackChain,
    Hooks,
    MissingCredential,
    Observation,
    PaginationDrift,
    ReleaseDate,
    ReleaseDatesQuery,
    RetryPolicy,
    SeriesQuery,
    VendorError,
)
from market_ports.adapters.fred import FRED, FRED_GRAPH, fred_provider
from market_ports.testing import ContractCase, replay_transport, write_cases
from market_ports_tests.conftest import T0

KEY = "k3y-not-real-0123456789abcdef"
OBS = "/fred/series/observations"
Q = SeriesQuery(series_ids=(" dgs2 ",), start=dt.date(2026, 1, 1), end=dt.date(2026, 2, 1))


def _obs(*dates: str, value: str = "1.5") -> list[dict[str, str]]:
    return [{"date": d, "value": value, "realtime_start": "2026-11-11", "realtime_end": "2026-11-11"} for d in dates]


def _bound(routes: dict[tuple[str, str], Any], provider: Any = FRED, **bind: Any) -> tuple[Any, Any]:
    transport, rec = replay_transport(routes)
    creds = {"api_key": KEY} if provider.credential_names else None
    bind.setdefault("retry", RetryPolicy(attempts=1))
    return provider.bind(credentials=creds, transport=transport, clock=lambda: T0, **bind), rec


async def test_every_page_is_fetched_until_count_and_the_key_reaches_only_the_vendor() -> None:
    pages = [
        {"units": "lin", "count": 3, "observations": _obs("2026-01-01", "2026-01-02")},
        {"units": "lin", "count": 3, "observations": _obs("2026-01-03")},
    ]
    bound, rec = _bound({("GET", OBS): pages})
    rows = await bound.fetch(Capability.SERIES, Q.model_dump())
    assert [r.obs_date.isoformat() for r in rows] == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert all(isinstance(r, Observation) and r.series_id == "DGS2" and r.value == Decimal("1.5") for r in rows)
    assert all(r.vintage_date is None and r.units == "lin" for r in rows)
    first, second = (dict(r.url.params) for r in rec.requests)
    assert first == {
        "series_id": "DGS2",
        "units": "lin",
        "observation_start": "2026-01-01",
        "observation_end": "2026-01-31",  # [start, end) -> FRED's inclusive end
        "sort_order": "asc",
        "file_type": "json",
        "limit": "100000",
        "offset": "0",
        "api_key": KEY,
    }
    assert second["offset"] == "2" and second["api_key"] == KEY


# -- acceptance 17: paging ends with "no more" or PaginationDrift, both directions ---------------


@pytest.mark.parametrize(
    ("pages", "max_pages", "detail"),
    [
        (
            [
                {"units": "lin", "count": 3, "observations": _obs("2026-01-01", "2026-01-02")},
                {"units": "lin", "count": 3, "observations": []},
            ],
            20,
            "an empty page at offset 2, 2 of 3",
        ),
        ([{"units": "lin", "count": 3, "observations": _obs("2026-01-01", "2026-01-02")}], 1, "after max_pages=1"),
        (
            [
                {"units": "lin", "count": 3, "observations": _obs("2026-01-01", "2026-01-02")},
                {"units": "lin", "count": 4, "observations": _obs("2026-01-03")},
            ],
            20,
            "count 4 .was 3. at offset 2",
        ),
        ([{"units": "lin", "observations": _obs("2026-01-01")}], 20, "count None"),
        ([{"units": "lin", "count": 1, "observations": _obs("2026-01-01", "2026-01-02")}], 20, "2 rows, FRED stated 1"),
    ],
)
async def test_a_short_or_inconsistent_read_is_pagination_drift(pages: list[Any], max_pages: int, detail: str) -> None:
    bound, _ = _bound({("GET", OBS): pages}, fred_provider(max_pages=max_pages))
    with pytest.raises(PaginationDrift, match=detail):
        await bound.fetch(Capability.SERIES, Q.model_dump())
    chain = FallbackChain(Capability.SERIES, [_bound({("GET", OBS): pages}, fred_provider(max_pages=max_pages))[0]])
    with pytest.raises(AllTiersFailed) as info:
        await chain.fetch(Q.model_dump())
    assert info.value.failures[0].reason is FailureReason.DRIFT and info.value.verdict == "broken"


async def test_the_complete_replay_of_the_same_pages_passes() -> None:
    pages = [
        {"units": "lin", "count": 3, "observations": _obs("2026-01-01", "2026-01-02")},
        {"units": "lin", "count": 3, "observations": _obs("2026-01-03")},
    ]
    bound, _ = _bound({("GET", OBS): pages}, fred_provider(max_pages=2))
    assert len(await bound.fetch(Capability.SERIES, Q.model_dump())) == 3


async def test_a_zero_count_is_one_request_and_no_rows() -> None:
    bound, rec = _bound({("GET", OBS): {"units": "lin", "count": 0, "observations": []}})
    assert await bound.fetch(Capability.SERIES, Q.model_dump()) == [] and len(rec.requests) == 1


# -- units at bind time, as_of in the query ------------------------------------------------------


async def test_units_are_fixed_by_the_provider_and_as_of_asks_alfred_for_one_vintage() -> None:
    body = {"units": "pch", "count": 1, "observations": _obs("2026-01-01")}
    bound, rec = _bound({("GET", OBS): body}, fred_provider(units="pch"))
    q = Q.model_copy(update={"as_of": dt.date(2026, 2, 13)})
    (row,) = await bound.fetch(Capability.SERIES, q.model_dump())
    params = rec.requests[0].url.params
    assert (params["units"], params["realtime_start"], params["realtime_end"]) == ("pch", "2026-02-13", "2026-02-13")
    assert row.units == "pch" and row.vintage_date == dt.date(2026, 11, 11)


async def test_rows_outside_the_half_open_range_are_dropped() -> None:
    body = {"units": "lin", "count": 3, "observations": _obs("2025-12-31", "2026-01-01", "2026-02-01")}
    bound, _ = _bound({("GET", OBS): body})
    assert [r.obs_date for r in await bound.fetch(Capability.SERIES, Q.model_dump())] == [dt.date(2026, 1, 1)]


async def test_a_non_numeric_marker_is_a_contract_violation_not_a_value_error() -> None:
    bound, _ = _bound({("GET", OBS): {"units": "lin", "count": 1, "observations": _obs("2026-01-02", value="ND")}})
    with pytest.raises(ContractViolation, match="not a number: 'ND'"):
        await bound.fetch(Capability.SERIES, Q.model_dump())
    bound, _ = _bound({("GET", OBS): {"units": "lin", "count": 1, "observations": _obs("2026-01-02", value=".")}})
    assert [r.value for r in await bound.fetch(Capability.SERIES, Q.model_dump())] == [None]


async def test_vintages_page_too() -> None:
    body = {"count": 3, "vintage_dates": ["2026-01-13", "2026-02-13", "2026-03-12"]}
    bound, rec = _bound({("GET", "/fred/series/vintagedates"): body})
    q = {"series_ids": ["cpiaucsl"], "start": "2026-01-01", "end": "2026-03-12"}
    rows = await bound.fetch(Capability.SERIES_VINTAGES, q)
    assert [(r.series_id, r.vintage_date.isoformat()) for r in rows] == [
        ("CPIAUCSL", "2026-01-13"),
        ("CPIAUCSL", "2026-02-13"),
    ]
    assert rec.requests[0].url.params["realtime_end"] == "2026-03-11"


# -- acceptance 15: the key in no log record, error, hook or cassette; both directions -----------


def _everything(records: list[logging.LogRecord]) -> str:
    return "\n".join(f"{r.name} {r.getMessage()} {r.args!r} {r.__dict__!r}" for r in records)


async def test_a_refused_and_retried_request_leaves_the_key_in_no_record_at_any_level(
    every_record: list[logging.LogRecord], tmp_path: Path
) -> None:
    body = {"error_code": 400, "error_message": "Bad Request.  The series does not exist."}
    hooked: list[Any] = []
    bound, rec = _bound(
        {("GET", OBS): [httpx.Response(503), httpx.Response(400, json=body)]},
        retry=RetryPolicy(attempts=2),
        hooks=Hooks(on_attempt_failed=hooked.append, on_result=hooked.append),
    )
    with pytest.raises(VendorError) as info:
        await bound.fetch(Capability.SERIES, {**Q.model_dump(), "series_ids": ["NOPE"]})
    assert info.value.status == 400 and [r.url.params["api_key"] for r in rec.requests] == [KEY, KEY]
    text = _everything(every_record)
    assert "HTTP Request" in text and "api.stlouisfed.org" in text  # httpx logged both requests
    assert KEY not in text and KEY not in repr(hooked)
    chain: BaseException | None = info.value
    while chain is not None:
        assert KEY not in str(chain) and KEY not in repr(chain)
        chain = chain.__cause__ or chain.__context__
    case = ContractCase(name="leak", received_at=T0, payload={"url": str(rec.requests[0].url)}, expect=[])
    with pytest.raises(ValueError, match="refusing to write"):
        write_cases(tmp_path / "c.json", [case], secrets=[KEY])
    assert not (tmp_path / "c.json").exists()


async def test_with_the_filter_removed_the_same_capture_does_see_the_key(every_record: list[logging.LogRecord]) -> None:
    saved = {n: logging.getLogger(n).filters[:] for n in ("httpx", "httpcore")}
    for n, fs in saved.items():
        for f in fs:
            logging.getLogger(n).removeFilter(f)
    try:
        transport, _ = replay_transport({("GET", OBS): {"units": "lin", "count": 0, "observations": []}})
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get(f"https://api.stlouisfed.org{OBS}", params={"api_key": KEY})
        assert KEY in _everything(every_record)  # the capture is live: the clean result above is real
    finally:
        for n, fs in saved.items():
            for f in fs:
                logging.getLogger(n).addFilter(f)


def test_the_key_is_named_never_given() -> None:
    assert FRED.credential_names == ("api_key",)
    with pytest.raises(MissingCredential, match="api_key"):
        FRED.bind()


def test_a_series_id_is_one_path_safe_token() -> None:
    with pytest.raises(ValidationError, match="pattern"):
        SeriesQuery.model_validate({"series_ids": ["DGS2&api_key=x"], "start": "2026-01-01", "end": "2026-01-02"})


# -- the keyless graph CSV -----------------------------------------------------------------------


async def test_the_graph_csv_follows_a_listed_redirect_and_needs_no_key() -> None:
    csv = "observation_date,DGS2\n2026-01-09,4.80\n2026-01-12,\n2026-01-13,4.79\n2026-02-01,4.70\n"
    routes = {
        ("GET", "/graph/fredgraph.csv"): httpx.Response(
            302, headers={"Location": "https://fred.stlouisfed.org/final.csv"}
        ),
        ("GET", "/final.csv"): httpx.Response(200, text=csv),
    }
    bound, rec = _bound(routes, FRED_GRAPH)
    q = Q.model_copy(update={"start": dt.date(2026, 1, 10)})
    rows = await bound.fetch(Capability.SERIES, q.model_dump())
    assert [(r.obs_date.isoformat(), r.value) for r in rows] == [("2026-01-12", None), ("2026-01-13", Decimal("4.79"))]
    assert dict(rec.requests[0].url.params) == {"id": "DGS2", "cosd": "2026-01-10", "coed": "2026-01-31"}
    assert "api_key" not in str(rec.requests[0].url)


async def test_a_graph_redirect_off_its_host_is_refused_before_it_is_followed() -> None:
    routes = {
        ("GET", "/graph/fredgraph.csv"): httpx.Response(302, headers={"Location": "https://evil.invalid/x.csv"}),
    }
    bound, rec = _bound(routes, FRED_GRAPH)
    with pytest.raises(VendorError, match="off the allowed https hosts"):
        await bound.fetch(Capability.SERIES, Q.model_dump())
    assert len(rec.requests) == 1


async def test_the_graph_csv_refuses_a_vintage_rather_than_answer_with_the_latest() -> None:
    bound, rec = _bound({}, FRED_GRAPH)
    with pytest.raises(ValidationError, match="latest vintage only"):
        await bound.fetch(Capability.SERIES, {**Q.model_dump(), "as_of": "2026-02-13"})
    assert rec.requests == []


def test_graph_payload_shapes_that_are_not_a_csv() -> None:
    from market_ports.fetcher import Receipt

    f = FRED_GRAPH.fetcher(Capability.SERIES)
    q = f.transform_query(Q.model_dump())
    receipt = Receipt("fred_graph", T0)
    for data, match in [
        (None, "one CSV per series"),
        ({"DGS2": None}, "header"),
        ({"DGS2": "observation_date,DGS2\n2026-01-09\n"}, "fewer than two"),
    ]:
        with pytest.raises(ValidationError, match=match):
            f.transform(q, data, receipt)
    assert [r.value for r in f.transform(q, {"DGS2": "observation_date,DGS2\n\n2026-01-09,.\n"}, receipt)] == [None]


# -- release dates: the published schedule ahead included ---------------------------------------


async def test_release_dates_send_the_schedule_flag_and_an_inclusive_end_and_dedupe() -> None:
    body = {
        "count": 3,
        "release_dates": [
            {"release_id": 10, "date": "2026-12-10"},
            {"release_id": 10, "date": "2026-12-10"},
            {"release_id": 10, "date": "2027-01-13"},
        ],
    }
    bound, rec = _bound({("GET", "/fred/release/dates"): body})
    q = {"release_ids": ["10", "10"], "start": "2026-12-01", "end": "2027-02-01"}
    rows = await bound.fetch(Capability.RELEASE_DATES, q)
    assert [(r.release_id, r.release_date.isoformat()) for r in rows] == [("10", "2026-12-10"), ("10", "2027-01-13")]
    assert all(isinstance(r, ReleaseDate) and r.source == "fred" for r in rows)
    (only,) = rec.requests  # the duplicate id is asked once
    assert dict(only.url.params) == {
        "release_id": "10",
        "realtime_start": "2026-12-01",
        "realtime_end": "2027-01-31",  # [start, end) -> FRED's inclusive end
        "include_release_dates_with_no_data": "true",
        "sort_order": "asc",
        "file_type": "json",
        "limit": "10000",
        "offset": "0",
        "api_key": KEY,
    }


async def test_release_dates_page_and_a_short_read_is_pagination_drift() -> None:
    pages = [
        {"count": 2, "release_dates": [{"release_id": 50, "date": "2026-12-04"}]},
        {"count": 2, "release_dates": [{"release_id": 50, "date": "2027-01-08"}]},
    ]
    bound, rec = _bound({("GET", "/fred/release/dates"): pages})
    q = {"release_ids": ["50"], "start": "2026-12-01", "end": "2027-02-01"}
    assert len(await bound.fetch(Capability.RELEASE_DATES, q)) == 2 and len(rec.requests) == 2
    short = [{"count": 2, "release_dates": [{"release_id": 50, "date": "2026-12-04"}]}]
    bound, _ = _bound({("GET", "/fred/release/dates"): short}, fred_provider(max_pages=1))
    with pytest.raises(PaginationDrift, match="after max_pages=1"):
        await bound.fetch(Capability.RELEASE_DATES, q)


def test_a_release_id_is_one_path_safe_token() -> None:
    with pytest.raises(ValidationError, match="pattern"):
        ReleaseDatesQuery.model_validate({"release_ids": ["10&api_key=x"], "start": "2026-01-01", "end": "2026-01-02"})
