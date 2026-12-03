"""Atlanta Fed Market Probability Tracker adapter: the history workbook (`RATE_PROBABILITIES`).

The Federal Reserve Bank of Atlanta's Market Probability Tracker estimates, from three-month SOFR
options, the probability distribution of average SOFR over successive three-month reference
windows, and publishes the history as one keyless workbook (`WORKBOOK_URL`), linked from the
tracker page (`PAGE`).

Sheet `DATA` is long, one statistic per row: `date` (the observation date), `reference_start`
(the first day of the window), `target_range` (the policy target range in force on `date`, as
`"475bps - 500bps"`), `field` and `value`. The fields, per the workbook's own DICTIONARY sheet:

- `Rate: 25th percentile`, `Rate: mean`, `Rate: mode`, `Rate: 75th percentile`: basis points;
- `Prob: cut` / `Prob: hike`: percent below / above the target range in force on `date`;
- `Prob: <lo>bps - <hi>bps`: percent inside each 25 bp range.

Each (`date`, `reference_start`) becomes one `RateDistribution`. `reference_start` starts a
window, not a policy meeting; mapping windows to meetings is the consumer's call. A field name
this adapter does not know is counted (`unknown_field`), never guessed into a column; two
different values for one statistic, or two target ranges in one group, fail the contract.

The workbook moves. Its old path answered HTTP 200 with an HTML "not found" page, so a body that
is not a workbook (no zip signature) is never parsed: the adapter reads the tracker page once for
its current `mpt_histdata.xlsx` link (same host, https), fetches that, and reports the stale path
as one `AttemptFailedEvent` (`error="WorkbookMoved"`) so the binding can count it. A second body
that is not a workbook is a `VendorError` naming the page's link (or its absence).

Decoding is openpyxl in read-only mode (the `atlantafed` extra), off the event loop: the sheet
holds hundreds of thousands of rows (about 15 s). The sheet declares its dimension as `A1`, which
the shared decoder resets (`adapters._xlsx`). Only rows observed inside the query's `[start,
end)` (and the header) are kept, so a payload, and a recorded case, is the window and not the
whole history. Library checked: openpyxl, the standard xlsx reader, as the SSGA adapter uses it.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, ClassVar, override
from urllib.parse import urlsplit

from pydantic import BaseModel
from pyrate_limiter import Duration, Rate

from market_ports.adapters import _xlsx
from market_ports.adapters._util import dec, drift
from market_ports.capabilities import Capability
from market_ports.errors import ProviderMisconfigured, VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.hooks import AttemptFailedEvent
from market_ports.http import FetchContext
from market_ports.models import RateBucket, RateDistribution
from market_ports.provider import Provider
from market_ports.queries import RateProbabilitiesQuery
from market_ports.registry import hookimpl

__all__ = [
    "ATLANTAFED",
    "COLUMNS",
    "HOST",
    "PAGE",
    "WORKBOOK_URL",
    "AtlantaFedTracker",
    "atlantafed_provider",
    "discover_workbook",
    "register_providers",
]

HOST = "www.atlantafed.org"
PAGE = f"https://{HOST}/research-and-data/data/market-probability-tracker"
WORKBOOK_URL = (
    f"https://{HOST}/-/media/Project/Atlanta/FRBA/Documents/research-and-data/data/"
    "market-probability-tracker/mpt_histdata.xlsx"
)
#: The `DATA` sheet's header, in order.
COLUMNS = ("date", "reference_start", "target_range", "field", "value")
SHEET = "DATA"
#: The workbook inflates to about 70 MiB today; the cap leaves room to grow and stops a bomb.
MAX_INFLATED = 512 * 1024 * 1024

_HREF = re.compile(r'href="([^"]*/mpt_histdata\.xlsx)"', re.IGNORECASE)
_RANGE = re.compile(r"^\s*(-?\d+)\s*bps\s*-\s*(-?\d+)\s*bps\s*$", re.IGNORECASE)
_EXCEL_EPOCH = dt.date(1899, 12, 30)  # the 1900 date system, its leap-year bug included
_RATES = {
    "rate: 25th percentile": "rate_p25_bps",
    "rate: mean": "rate_mean_bps",
    "rate: mode": "rate_mode_bps",
    "rate: 75th percentile": "rate_p75_bps",
    "prob: cut": "prob_below_pct",
    "prob: hike": "prob_above_pct",
}


def discover_workbook(page_html: str) -> str | None:
    """The tracker page's `mpt_histdata.xlsx` link, absolute; None when absent or off-host."""
    m = _HREF.search(page_html)
    if not m:
        return None
    href = m.group(1)
    if href.startswith("/") and not href.startswith("//"):
        return f"https://{HOST}{href}"
    return href if href.startswith(f"https://{HOST}/") else None


def _day(value: Any) -> dt.date | None:
    """A sheet date: ISO text (a date or a datetime), or an Excel serial day number."""
    if isinstance(value, int) and not isinstance(value, bool):
        return _EXCEL_EPOCH + dt.timedelta(days=value)
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return _EXCEL_EPOCH + dt.timedelta(days=int(value))
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _range(value: Any) -> tuple[int, int] | None:
    m = _RANGE.match(value) if isinstance(value, str) else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def _is_workbook(content: bytes) -> bool:
    return content[:4] == b"PK\x03\x04"


class _Group:
    """The statistics of one (observation date, window) as the rows arrive."""

    def __init__(self, target: tuple[int, int] | None) -> None:
        self.target = target
        self.stats: dict[str, Decimal | None] = {}
        self.buckets: dict[tuple[int, int], Decimal] = {}


class AtlantaFedTracker(Fetcher[RateProbabilitiesQuery, RateDistribution]):
    """The tracker's history workbook (`RATE_PROBABILITIES`), filtered to observation dates."""

    query_model: ClassVar[type[BaseModel]] = RateProbabilitiesQuery

    def __init__(self, *, workbook_url: str = WORKBOOK_URL) -> None:
        """Read `workbook_url` (an https URL on `HOST`) first, the tracker page only if it moved."""
        parts = urlsplit(workbook_url)
        if parts.scheme != "https" or parts.hostname != HOST:
            raise ProviderMisconfigured(f"the tracker workbook is served from https://{HOST}/, not {workbook_url}")
        self.workbook_url = workbook_url

    async def _workbook(self, ctx: FetchContext) -> tuple[bytes, str]:
        response = await ctx.request("GET", self.workbook_url)
        if _is_workbook(response.content):
            return response.content, self.workbook_url
        page = await ctx.request("GET", PAGE)
        found = discover_workbook(page.text)
        if found and found != self.workbook_url:
            moved = await ctx.request("GET", found)
            if _is_workbook(moved.content):
                event = AttemptFailedEvent(ctx.provider, 1, response.status_code, "WorkbookMoved")
                ctx.hooks.attempt_failed(event)
                return moved.content, found
        links = f"links {found}" if found else "links no mpt_histdata.xlsx"
        raise VendorError(
            ctx.provider,
            f"{self.workbook_url} answered with no workbook (the file moved) and the tracker page {links}",
            response.status_code,
        )

    @override
    async def extract(self, query: RateProbabilitiesQuery, ctx: FetchContext) -> Any:
        content, url = await self._workbook(ctx)

        def keep(cells: list[Any]) -> bool:
            if not cells:
                return False
            day = _day(cells[0])
            # the header, and any row whose date does not parse, go on to `transform` to be judged
            return day is None or query.contains(day)

        try:
            grid = await asyncio.to_thread(
                _xlsx.workbook_grid, content, extra="atlantafed", sheet=SHEET, max_inflated=MAX_INFLATED, keep=keep
            )
        except ImportError:
            raise
        except Exception as exc:
            raise VendorError(ctx.provider, f"the tracker workbook: {type(exc).__name__}: {exc}") from exc
        return {"url": url, "rows": grid}

    @override
    def transform(self, query: RateProbabilitiesQuery, data: Any, receipt: Receipt) -> Sequence[RateDistribution]:
        rows = data.get("rows") if isinstance(data, Mapping) else None
        if not isinstance(rows, list) or not rows:
            raise drift(("rows",), "no rows, not even the header")
        header = tuple(str(c).strip().lower() for c in rows[0][: len(COLUMNS)])
        if header != COLUMNS:
            raise drift(("header",), f"the DATA header is {header}, not {COLUMNS}")
        groups: dict[tuple[dt.date, dt.date], _Group] = {}
        for i, raw in enumerate(rows[1:], start=1):
            cells = [*list(raw), None, None, None, None, None][: len(COLUMNS)]
            observed, window = _day(cells[0]), _day(cells[1])
            if observed is None:
                raise drift((i, "date"), f"not a date: {str(cells[0])[:40]!r}")
            if not query.contains(observed):
                continue
            if window is None:
                raise drift((i, "reference_start"), f"not a date: {str(cells[1])[:40]!r}")
            target = None if cells[2] in (None, "") else _range(cells[2])
            if cells[2] not in (None, "") and target is None:
                raise drift((i, "target_range"), f"not a bps range: {str(cells[2])[:40]!r}")
            group = groups.setdefault((observed, window), _Group(target))
            if group.target != target:
                raise drift((i, "target_range"), f"{target} beside {group.target} for one window")
            self._add(group, str(cells[3] or "").strip(), dec(cells[4]), (i, "value"), receipt)
        return [self._row(key, groups[key], receipt) for key in sorted(groups)]

    @staticmethod
    def _add(group: _Group, field: str, value: Decimal | None, loc: tuple[int, str], receipt: Receipt) -> None:
        name = field.lower()
        if name in _RATES:
            slot = _RATES[name]
            if slot in group.stats and group.stats[slot] != value:
                raise drift(loc, f"two values for {field!r} in one window")
            group.stats[slot] = value
            return
        bounds = _range(field[len("prob:") :]) if name.startswith("prob:") else None
        if bounds is None:
            receipt.drop("unknown_field")
            return
        if value is None:
            receipt.drop("blank_bucket")
            return
        if bounds in group.buckets and group.buckets[bounds] != value:
            raise drift(loc, f"two values for {field!r} in one window")
        group.buckets[bounds] = value

    @staticmethod
    def _row(key: tuple[dt.date, dt.date], group: _Group, receipt: Receipt) -> RateDistribution:
        low, high = group.target if group.target else (None, None)
        buckets = tuple(
            RateBucket(low_bps=lo, high_bps=hi, prob_pct=p) for (lo, hi), p in sorted(group.buckets.items())
        )
        fields: dict[str, Any] = {
            "observed": key[0],
            "window_start": key[1],
            "target_low_bps": low,
            "target_high_bps": high,
            "buckets": buckets,
            "source": receipt.source,
            "ts_recv": receipt.received_at,
        }
        return RateDistribution.model_validate(fields | group.stats)


def atlantafed_provider(*, workbook_url: str = WORKBOOK_URL) -> Provider:
    """The tracker provider, reading `workbook_url` first (an https URL on `HOST`)."""
    return Provider(
        name="atlantafed",
        has={Capability.RATE_PROBABILITIES: AtlantaFedTracker(workbook_url=workbook_url)},
        redirect_hosts=frozenset({HOST}),
        rates=(Rate(6, Duration.MINUTE),),
        description="Atlanta Fed Market Probability Tracker history workbook (SOFR-options-implied rate paths), no key",
    )


ATLANTAFED = atlantafed_provider()


@hookimpl
def register_providers(register: Any) -> None:
    """Register `ATLANTAFED`."""
    register(ATLANTAFED)
