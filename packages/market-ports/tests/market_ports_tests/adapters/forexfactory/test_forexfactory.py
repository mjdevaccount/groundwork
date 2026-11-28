"""The ForexFactory adapter: figures as numbers, and the extract path."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from market_ports import Capability, RetryPolicy, Unverified, VendorError
from market_ports.adapters.forexfactory import FOREXFACTORY, covered_week, parse_number
from market_ports.testing import replay_client


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("96.0", Decimal("96.0")),
        ("3.2%", Decimal("3.2")),
        ("-56.2B", Decimal("-56.2") * 10**9),
        ("1,234K", Decimal(1234000)),
        ("0.5M", Decimal(500000)),
        ("1.1T", Decimal("1.1") * 10**12),
        (" 7 ", Decimal(7)),
        ("", None),
        (None, None),
        ("Tentative", None),
        ("<0.1%", None),
    ],
)
def test_parse_number(raw: str | None, value: Decimal | None) -> None:
    assert parse_number(raw) == value


WEEK = [
    {
        "title": "Bank Holiday",
        "country": "CAD",
        "date": "2026-11-11T00:00:00-05:00",
        "impact": "Holiday",
        "forecast": "",
        "previous": "",
    },
    {
        "title": "CPI m/m",
        "country": "USD",
        "date": "2026-11-12T08:30:00-05:00",
        "impact": "High",
        "forecast": "0.3%",
        "previous": "0.4%",
        "actual": " ",
    },
]


class _Unmetered:
    """A budget that never waits (the feed's one-a-minute default would make each test a minute)."""

    async def acquire(self, weight: int = 1) -> float:
        return 0.0

    def observe(self, event: object) -> None:
        pass


def _bound(answer: object) -> tuple[object, object]:
    client, rec = replay_client({("GET", "/ff_calendar_thisweek.json"): answer})
    return FOREXFACTORY.bind(client=client, retry=RetryPolicy(attempts=1), budget=_Unmetered()), rec


async def test_extract_reads_the_week_file_and_filters_to_the_half_open_range() -> None:
    bound, rec = _bound([WEEK])
    async with bound:  # type: ignore[attr-defined]
        q = {"start": "2026-11-08", "end": "2026-11-15"}
        holiday, cpi = await bound.fetch(Capability.ECON_CALENDAR, q)  # type: ignore[attr-defined]
        (only,) = await bound.fetch(Capability.ECON_CALENDAR, {"start": "2026-11-12", "end": "2026-11-13"})  # type: ignore[attr-defined]
        assert await bound.fetch(Capability.ECON_CALENDAR, {"start": "2026-11-13", "end": "2026-11-14"}) == []  # type: ignore[attr-defined]
    assert only.title == "CPI m/m"
    assert cpi.ts_event == dt.datetime(2026, 11, 12, 13, 30, tzinfo=dt.UTC)
    assert (cpi.forecast, cpi.forecast_value, cpi.actual, cpi.actual_value) == ("0.3%", Decimal("0.3"), None, None)
    assert (holiday.impact, holiday.forecast, holiday.previous_value) == ("Holiday", None, None)
    assert rec.requests[0].url.host == "nfs.faireconomy.media"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("answer", "q", "match"),
    [
        ([WEEK], {"start": "2026-11-15", "end": "2026-11-20"}, "reaches outside it"),
        ([WEEK], {"start": "2026-11-07", "end": "2026-11-10"}, "reaches outside it"),
        ([[]], {"start": "2026-11-08", "end": "2026-11-15"}, "no event to date its week by"),
    ],
)
async def test_a_range_the_feed_does_not_cover_is_unverified_not_empty(
    answer: object, q: dict[str, str], match: str
) -> None:
    bound, _ = _bound(answer)
    with pytest.raises(Unverified, match=match):
        await bound.fetch(Capability.ECON_CALENDAR, q)  # type: ignore[attr-defined]


def test_the_covered_week_is_sunday_to_sunday_in_the_feed_s_offset() -> None:
    assert covered_week(WEEK) == (dt.date(2026, 11, 8), dt.date(2026, 11, 15))
    assert covered_week([{"date": "2026-11-08T18:00:00-05:00"}]) == (dt.date(2026, 11, 8), dt.date(2026, 11, 15))
    assert covered_week([{"date": "not a date"}]) is None and covered_week({}) is None


async def test_a_redirect_off_the_feed_host_is_refused() -> None:
    import httpx

    bound, rec = _bound(httpx.Response(302, headers={"Location": "https://elsewhere.invalid/f.json"}))
    with pytest.raises(VendorError, match="off the allowed https hosts"):
        await bound.fetch(Capability.ECON_CALENDAR, {"start": "2026-11-08", "end": "2026-11-15"})  # type: ignore[attr-defined]
    assert len(rec.requests) == 1  # type: ignore[attr-defined]
