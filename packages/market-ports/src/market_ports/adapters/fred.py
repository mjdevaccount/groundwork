"""FRED / ALFRED adapter: reference series (latest or one vintage), vintage dates, release dates.

Two providers, both serving the common `SeriesQuery` (`[start, end)` by observation date):

- `fred` (credential `api_key`): the FRED API. `SERIES` reads `series/observations` per series;
  `as_of=D` asks ALFRED for the values as published on D (`realtime_start = realtime_end = D`),
  the point-in-time view, and stamps each row's `vintage_date`. `SERIES_VINTAGES` reads
  `series/vintagedates`. `RELEASE_DATES` reads `release/dates` per release: every publication
  date in the range, the published schedule ahead included (`include_release_dates_with_no_data`),
  so a range reaching past today answers "when is the next print". FRED's server-side `units` transform is a BIND-TIME choice
  (`fred_provider(units="pch")`): one provider, one unit, stated once.
- `fred_graph` (no credential): the public graph CSV (`fredgraph.csv?id=`), latest vintage only,
  levels only. A query with `as_of` is refused (a `ValidationError`, reason QUERY), never
  answered with latest values. The endpoint HOLDS requests it dislikes rather than refusing them,
  so its retry timeout is longer.

THE KEY RIDES IN THE QUERY STRING (FRED accepts it nowhere else). `bind` adds it inside the
transport (`market_ports.credentials`), so the request httpx logs, raises with and attaches to a
response never carries it, and the `httpx` / `httpcore` loggers get a redacting filter.

PAGING never truncates silently: every page is fetched until the rows equal FRED's stated
`count`; a page that comes back empty early, a count that changes mid-read, or reaching
`max_pages` first raises `PaginationDrift`.

FRED's missing marker `.` is None; any other non-number (`ND`) is vendor drift (a
`ContractViolation`), never a raw ValueError.

No custom User-Agent is sent: FRED holds (never answers) some requests that carry a browser-like
one. Libraries checked: `fredapi` (pandas for one JSON GET, last release long ago),
`pandas-datareader` (graph CSV only, pandas); neither adds anything a GET does not.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Literal, Self, override

from pydantic import BaseModel, ConfigDict, model_validator
from pyrate_limiter import Duration, Rate

from market_ports.adapters._util import dec, drift
from market_ports.capabilities import Capability
from market_ports.credentials import QueryCredential
from market_ports.errors import PaginationDrift
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext, RetryPolicy
from market_ports.models import Observation, ReleaseDate, SeriesVintage
from market_ports.provider import Provider
from market_ports.queries import ReleaseDatesQuery, SeriesQuery, VintagesQuery
from market_ports.registry import hookimpl

__all__ = [
    "API_HOST",
    "FRED",
    "FRED_GRAPH",
    "FredReleaseDates",
    "FredSeries",
    "FredVintages",
    "GraphSeries",
    "Units",
    "fred_provider",
    "register_providers",
]

API_HOST = "api.stlouisfed.org"
API = f"https://{API_HOST}/fred"
GRAPH_HOST = "fred.stlouisfed.org"
GRAPH_CSV = f"https://{GRAPH_HOST}/graph/fredgraph.csv"
_OBS_PAGE = 100_000
_VINTAGE_PAGE = 10_000
_RELEASE_PAGE = 10_000
_ONE_DAY = dt.timedelta(days=1)

#: FRED's server-side transforms: `lin` levels, `chg` change, `ch1` change from a year ago, `pch`
#: % change, `pc1` % change from a year ago, `pca` compounded annual rate, `cch` / `cca`
#: continuously compounded, `log` natural log.
Units = Literal["lin", "chg", "ch1", "pch", "pc1", "pca", "cch", "cca", "log"]


def _iso(day: dt.date) -> str:
    return day.isoformat()


async def _pages(
    ctx: FetchContext, path: str, params: Mapping[str, Any], key: str, *, page: int, max_pages: int, cap: Capability
) -> dict[str, Any]:
    """Every page of a FRED list endpoint, merged into the first page's body.

    Raises:
        PaginationDrift: FRED's `count` and the rows fetched disagree, or `max_pages` came first.
    """
    first: dict[str, Any] | None = None
    items: list[Any] = []
    count: int | None = None
    pages = 0
    while count is None or len(items) < count:
        if pages == max_pages:
            raise PaginationDrift(
                ctx.provider, cap, f"{path}: {len(items)} of {count} rows after max_pages={max_pages}"
            )
        body: dict[str, Any] = await ctx.get_json(
            f"{API}/{path}", params={**params, "file_type": "json", "limit": page, "offset": len(items)}
        )
        pages += 1
        got = list(body.get(key) or [])
        stated = body.get("count")
        if not isinstance(stated, int) or (count is not None and stated != count):
            raise PaginationDrift(ctx.provider, cap, f"{path}: count {stated!r} (was {count!r}) at offset {len(items)}")
        count = stated
        first = first or body
        if not got and len(items) < count:
            raise PaginationDrift(
                ctx.provider, cap, f"{path}: an empty page at offset {len(items)}, {len(items)} of {count} rows"
            )
        items += got
    if len(items) != count:
        raise PaginationDrift(ctx.provider, cap, f"{path}: {len(items)} rows, FRED stated {count}")
    return {**(first or {}), key: items}


class _Obs(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    date: dt.date
    value: str
    realtime_start: dt.date


class _ObsBody(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    units: str
    observations: list[_Obs]


class _OneSeries(BaseModel):
    series_id: str
    body: dict[str, Any]


class _SeriesPayload(BaseModel):
    series: list[_OneSeries]


def _value(raw: str) -> Any:
    return None if raw.strip() in ("", ".") else dec(raw)


class FredSeries(Fetcher[SeriesQuery, Observation]):
    """`series/observations` (`SERIES`), one series per request, in the bound `units`.

    Args:
        units: FRED's transform for every value this fetcher returns.
        max_pages: a guard: a series needing more pages raises `PaginationDrift`.
    """

    query_model: ClassVar[type[BaseModel]] = SeriesQuery

    def __init__(self, *, units: Units = "lin", max_pages: int = 20) -> None:
        self.units: Units = units
        self.max_pages = max_pages

    @override
    async def extract(self, query: SeriesQuery, ctx: FetchContext) -> Any:
        out = []
        for sid in query.series_ids:
            params: dict[str, Any] = {
                "series_id": sid,
                "units": self.units,
                "observation_start": _iso(query.start),
                "observation_end": _iso(query.end - _ONE_DAY),  # FRED's end is inclusive
                "sort_order": "asc",
            }
            if query.as_of is not None:
                params |= {"realtime_start": _iso(query.as_of), "realtime_end": _iso(query.as_of)}
            body = await _pages(
                ctx,
                "series/observations",
                params,
                "observations",
                page=_OBS_PAGE,
                max_pages=self.max_pages,
                cap=Capability.SERIES,
            )
            out.append({"series_id": sid, "body": body})
        return {"series": out}

    @override
    def transform(self, query: SeriesQuery, data: Any, receipt: Receipt) -> Sequence[Observation]:
        rows: list[Observation] = []
        for one in _SeriesPayload.model_validate(data).series:
            body = _ObsBody.model_validate(one.body)
            rows += [
                Observation(
                    series_id=one.series_id,
                    obs_date=o.date,
                    value=_value(o.value),
                    units=body.units,
                    vintage_date=o.realtime_start if query.as_of is not None else None,
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
                for o in body.observations
                if query.contains(o.date)
            ]
        return rows


class _VintageBody(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    vintage_dates: list[dt.date]


class FredVintages(Fetcher[VintagesQuery, SeriesVintage]):
    """`series/vintagedates` (`SERIES_VINTAGES`): when a series' values were published or revised."""

    query_model: ClassVar[type[BaseModel]] = VintagesQuery

    def __init__(self, *, max_pages: int = 20) -> None:
        self.max_pages = max_pages

    @override
    async def extract(self, query: VintagesQuery, ctx: FetchContext) -> Any:
        out = []
        for sid in query.series_ids:
            params = {"series_id": sid, "realtime_start": _iso(query.start), "realtime_end": _iso(query.end - _ONE_DAY)}
            body = await _pages(
                ctx,
                "series/vintagedates",
                params,
                "vintage_dates",
                page=_VINTAGE_PAGE,
                max_pages=self.max_pages,
                cap=Capability.SERIES_VINTAGES,
            )
            out.append({"series_id": sid, "body": body})
        return {"series": out}

    @override
    def transform(self, query: VintagesQuery, data: Any, receipt: Receipt) -> Sequence[SeriesVintage]:
        rows: list[SeriesVintage] = []
        for one in _SeriesPayload.model_validate(data).series:
            body = _VintageBody.model_validate(one.body)
            rows += [
                SeriesVintage(
                    series_id=one.series_id, vintage_date=d, source=receipt.source, ts_recv=receipt.received_at
                )
                for d in body.vintage_dates
                if query.contains(d)
            ]
        return rows


class _ReleaseDate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    date: dt.date


class _ReleaseBody(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    release_dates: list[_ReleaseDate]


class _OneRelease(BaseModel):
    release_id: str
    body: dict[str, Any]


class _ReleasePayload(BaseModel):
    releases: list[_OneRelease]


class FredReleaseDates(Fetcher[ReleaseDatesQuery, ReleaseDate]):
    """`release/dates` (`RELEASE_DATES`): when each release is published, scheduled dates included.

    FRED filters release dates by the real-time period, so the range is sent as `realtime_start`
    / `realtime_end` (inclusive; the query's end is exclusive). A date FRED repeats is one row.
    """

    query_model: ClassVar[type[BaseModel]] = ReleaseDatesQuery

    def __init__(self, *, max_pages: int = 20) -> None:
        self.max_pages = max_pages

    @override
    async def extract(self, query: ReleaseDatesQuery, ctx: FetchContext) -> Any:
        out = []
        for rid in query.release_ids:
            params = {
                "release_id": rid,
                "realtime_start": _iso(query.start),
                "realtime_end": _iso(query.end - _ONE_DAY),
                "include_release_dates_with_no_data": "true",
                "sort_order": "asc",
            }
            body = await _pages(
                ctx,
                "release/dates",
                params,
                "release_dates",
                page=_RELEASE_PAGE,
                max_pages=self.max_pages,
                cap=Capability.RELEASE_DATES,
            )
            out.append({"release_id": rid, "body": body})
        return {"releases": out}

    @override
    def transform(self, query: ReleaseDatesQuery, data: Any, receipt: Receipt) -> Sequence[ReleaseDate]:
        rows: list[ReleaseDate] = []
        for one in _ReleasePayload.model_validate(data).releases:
            days = sorted(
                {d.date for d in _ReleaseBody.model_validate(one.body).release_dates if query.contains(d.date)}
            )
            rows += [
                ReleaseDate(
                    release_id=one.release_id, release_date=d, source=receipt.source, ts_recv=receipt.received_at
                )
                for d in days
            ]
        return rows


class _LatestOnly(SeriesQuery):
    @model_validator(mode="after")
    def _no_vintage(self) -> Self:
        if self.as_of is not None:
            raise ValueError("the graph CSV serves the latest vintage only; `as_of` needs the `fred` API provider")
        return self


class _GraphRow(BaseModel):
    date: dt.date
    value: str


class GraphSeries(Fetcher[SeriesQuery, Observation]):
    """`fredgraph.csv?id=` (`SERIES`, no key): latest-vintage levels. A blank or `.` value is None."""

    query_model: ClassVar[type[BaseModel]] = SeriesQuery

    @override
    def transform_query(self, params: Mapping[str, Any]) -> SeriesQuery:
        return SeriesQuery.model_validate(_LatestOnly.model_validate(dict(params)).model_dump())

    @override
    async def extract(self, query: SeriesQuery, ctx: FetchContext) -> Any:
        out = {}
        for sid in query.series_ids:
            params = {"id": sid, "cosd": _iso(query.start), "coed": _iso(query.end - _ONE_DAY)}
            out[sid] = (await ctx.request("GET", GRAPH_CSV, params=params)).text
        return out

    @override
    def transform(self, query: SeriesQuery, data: Any, receipt: Receipt) -> Sequence[Observation]:
        if not isinstance(data, Mapping):
            raise drift((), "expected one CSV per series id")
        out: list[Observation] = []
        for sid, text in data.items():
            rows = list(csv.reader(io.StringIO(text if isinstance(text, str) else "")))
            if not rows or len(rows[0]) < 2:
                raise drift((sid, "header"), "no `date,<series>` header row")
            for i, r in enumerate(rows[1:], start=1):
                if not r:
                    continue
                if len(r) < 2:
                    raise drift((sid, i), "a row with fewer than two columns")
                g = _GraphRow.model_validate({"date": r[0].strip(), "value": r[1]})
                if not query.contains(g.date):
                    continue
                out.append(
                    Observation(
                        series_id=str(sid),
                        obs_date=g.date,
                        value=_value(g.value),
                        units="lin",
                        source=receipt.source,
                        ts_recv=receipt.received_at,
                    )
                )
        return out


def fred_provider(*, units: Units = "lin", max_pages: int = 20) -> Provider:
    """A FRED API `Provider` whose `SERIES` values are all in `units`.

    Args:
        units: FRED's server-side transform, fixed for this provider.
        max_pages: the paging guard (a series needing more raises `PaginationDrift`).
    """
    return Provider(
        name="fred",
        credential_names=("api_key",),
        query_credentials=(QueryCredential("api_key", "api_key", frozenset({API_HOST})),),
        has={
            Capability.SERIES: FredSeries(units=units, max_pages=max_pages),
            Capability.SERIES_VINTAGES: FredVintages(max_pages=max_pages),
            Capability.RELEASE_DATES: FredReleaseDates(max_pages=max_pages),
        },
        # 120 requests a minute per key; back-to-back bursts draw 429s, so also 2 a second.
        rates=(Rate(2, Duration.SECOND), Rate(120, Duration.MINUTE)),
        description=f"FRED / ALFRED API: series ({units}) at the latest or one vintage, vintage dates, release dates",
    )


#: The FRED API in levels.
FRED: Provider = fred_provider()

#: The keyless graph CSV. Slow on long histories, and it holds requests rather than refusing.
FRED_GRAPH = Provider(
    name="fred_graph",
    has={Capability.SERIES: GraphSeries()},
    rates=(Rate(1, Duration.SECOND),),
    retry=RetryPolicy(attempts=2, timeout=90.0),
    redirect_hosts=frozenset({GRAPH_HOST}),
    description="FRED graph CSV, no key: latest-vintage levels",
)


@hookimpl
def register_providers(register: Any) -> None:
    """Register `FRED` and `FRED_GRAPH`."""
    register(FRED)
    register(FRED_GRAPH)
