"""ForexFactory economic-calendar adapter: the free weekly JSON feed (`ECON_CALENDAR`).

    https://nfs.faireconomy.media/ff_calendar_thisweek.json

One JSON array per week: `{title, country, date, impact, forecast, previous}` per event, `date`
an ISO instant with the feed's own offset, `country` a currency code (`USD`, `EUR`, ... `All`).
Only `thisweek` is served (`lastweek` / `nextweek` answer 404). The free feed carries NO
`actual`: the field is kept for the day it returns, and a consumer that needs actuals joins
another source.

The common `CalendarQuery` asks for `[start, end)` by UTC date. The feed covers one week, Sunday
through Saturday in its own offset (read from its first event), and a range reaching outside
that week is refused with `Unverified`: an empty answer for days the feed does not publish would
read as "no events", which it is not. Inside the week, events are filtered to the range.

Every event becomes a row; filtering by country or impact is the consumer's call. Numbers keep
the vendor's string beside the parsed value (`"254K"` -> 254000, `"-56.2B"` -> -56200000000,
`"0.3%"` -> 0.3, blank -> None, anything else -> None with the string kept). An event missing its
title, country or date fails the contract. An all-day event carries midnight in the feed's offset;
the feed does not mark it otherwise.

The feed is a static file the vendor asks clients not to hammer: the default budget is one
request a minute. A redirect is followed only to the feed's own host over https. Library
checked: none; one JSON GET.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, ClassVar, override

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from pyrate_limiter import Duration, Rate

from market_ports.capabilities import Capability
from market_ports.errors import Unverified
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext
from market_ports.models import CalendarEvent
from market_ports.provider import Provider
from market_ports.queries import CalendarQuery
from market_ports.registry import hookimpl

__all__ = ["FOREXFACTORY", "HOST", "ForexFactoryCalendar", "covered_week", "parse_number", "register_providers"]

HOST = "nfs.faireconomy.media"
URL = f"https://{HOST}/ff_calendar_{{week}}.json"
_NUMBER = re.compile(r"^(-?\d+(?:\.\d+)?)\s*([KMBT%])?$")
_SCALE = {"K": Decimal(1000), "M": Decimal(10) ** 6, "B": Decimal(10) ** 9, "T": Decimal(10) ** 12}


def parse_number(raw: str | None) -> Decimal | None:
    """A calendar figure as a number: `"96.0"` 96.0, `"-56.2B"` -5.62e10, `"3.2%"` 3.2, else None."""
    s = (raw or "").strip().replace(",", "")
    m = _NUMBER.match(s)
    if not m:
        return None
    value = Decimal(m.group(1))
    suffix = m.group(2)
    return value * _SCALE[suffix] if suffix in _SCALE else value


class _Event(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    title: str = Field(min_length=1)
    country: str = Field(min_length=1)
    date: AwareDatetime
    impact: str | None = None
    forecast: str | None = None
    previous: str | None = None
    actual: str | None = None

    @field_validator("impact", "forecast", "previous", "actual")
    @classmethod
    def _blank(cls, v: str | None) -> str | None:
        return v.strip() or None if v is not None else None


class _Week(BaseModel):
    events: list[_Event]


def covered_week(events: Any) -> tuple[dt.date, dt.date] | None:
    """The `[Sunday, next Sunday)` the feed covers, from its first event's own date; None if unknowable."""
    first = events[0] if isinstance(events, list) and events and isinstance(events[0], dict) else None
    try:
        day = dt.datetime.fromisoformat(str(first["date"])).date() if first else None
    except (KeyError, ValueError):
        return None
    if day is None:
        return None
    sunday = day - dt.timedelta(days=(day.weekday() + 1) % 7)
    return sunday, sunday + dt.timedelta(days=7)


class ForexFactoryCalendar(Fetcher[CalendarQuery, CalendarEvent]):
    """The weekly calendar JSON (`ECON_CALENDAR`), filtered to the query's `[start, end)`."""

    query_model: ClassVar[type[BaseModel]] = CalendarQuery

    @override
    async def extract(self, query: CalendarQuery, ctx: FetchContext) -> Any:
        events = await ctx.get_json(URL.format(week="thisweek"))
        week = covered_week(events)
        if week is None:
            raise Unverified(ctx.provider, "the weekly feed came back with no event to date its week by")
        if query.start < week[0] or query.end > week[1]:
            raise Unverified(
                ctx.provider,
                f"the feed covers {week[0]}..{week[1] - dt.timedelta(days=1)}; "
                f"the range {query.start}..{query.end - dt.timedelta(days=1)} reaches outside it",
            )
        return events

    @override
    def transform(self, query: CalendarQuery, data: Any, receipt: Receipt) -> Sequence[CalendarEvent]:
        week = _Week.model_validate({"events": data})
        return [
            CalendarEvent(
                title=e.title,
                country=e.country,
                ts_event=e.date,
                impact=e.impact,
                forecast=e.forecast,
                previous=e.previous,
                actual=e.actual,
                forecast_value=parse_number(e.forecast),
                previous_value=parse_number(e.previous),
                actual_value=parse_number(e.actual),
                source=receipt.source,
                ts_recv=receipt.received_at,
            )
            for e in week.events
            if query.contains_instant(e.date)
        ]


FOREXFACTORY = Provider(
    name="forexfactory",
    has={Capability.ECON_CALENDAR: ForexFactoryCalendar()},
    redirect_hosts=frozenset({HOST}),
    rates=(Rate(1, Duration.MINUTE),),
    description="ForexFactory weekly economic calendar JSON, no key, no actuals",
)


@hookimpl
def register_providers(register: Any) -> None:
    """Register `FOREXFACTORY`."""
    register(FOREXFACTORY)
