"""What yfinance serves for a common `BarsQuery`: the interval strings, and how far back each reaches.

Yahoo's chart API, as yfinance 1.8 drives it (`scrapers/history.py`):

- `1m`: the last 30 days, and at most 8 days per request (yfinance itself pages `period="max"`
  by `end - 691200` s). The adapter refuses a `start` older than `INTRADAY_REACH` and splits a
  longer range into `MAX_1M_SPAN` pieces, one request each.
- `2m` - `30m` and `90m`: the last 60 days. `1h`: the last 730 days.

A `start` past the reach is refused BEFORE any request (a `VendorError`, so a chain falls
through): Yahoo answers it with an empty frame that would otherwise read as "no data". Each
reach is the stated limit less a day of slack. `YahooBars.reach` publishes the same table, so a
window planned at the reach floor (`market_ports.incremental.plan_window`) is served: the refusal
allows `PLAN_GRACE` for the time between planning and fetching, still inside that day of slack.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from types import MappingProxyType

from market_ports.queries import DAILY, BarsQuery

__all__ = [
    "INTERVALS",
    "INTRADAY_REACH",
    "MAX_1M_SPAN",
    "MAX_START",
    "PERIODS",
    "PLAN_GRACE",
    "interval_seconds",
    "period_span",
    "spans",
]

#: `BarsQuery.interval_s` -> yfinance's interval string.
INTERVALS: Mapping[int, str] = MappingProxyType(
    {60: "1m", 120: "2m", 300: "5m", 900: "15m", 1800: "30m", 3600: "1h", 5400: "90m", DAILY: "1d"}
)
#: yfinance's interval string -> `interval_s`: the inverse of `INTERVALS`, plus `60m` (yfinance's
#: other spelling of `1h`).
_SECONDS: Mapping[str, int] = MappingProxyType({**{v: k for k, v in INTERVALS.items()}, "60m": 3600})

#: The `period` strings yfinance documents for `Ticker.history`.
PERIODS = ("1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max")
#: yfinance's floor for `period="max"`: it clamps an earlier start to 1900-01-01.
MAX_START = dt.datetime(1900, 1, 1, tzinfo=dt.UTC)
_UNIT_DAYS = (("wk", 7), ("mo", 30), ("d", 1), ("y", 365))


def interval_seconds(interval: str) -> int | None:
    """A yfinance interval string (`"5m"`, `"1h"`, `"60m"`, `"1d"`) as `interval_s`; None if unknown."""
    return _SECONDS.get(interval.strip().lower())


def period_span(period: str, *, today: dt.date) -> dt.timedelta | None:
    """A yfinance `period` string as a span; None for `max` (from `MAX_START`).

    `ytd` runs from January 1st of `today`, inclusive. Any `<n>d`, `<n>wk`, `<n>mo` (30 days) or
    `<n>y` (365 days) is read, not only `PERIODS`.

    Raises:
        ValueError: not a yfinance period.
    """
    p = period.strip().lower()
    if p == "max":
        return None
    if p == "ytd":
        return today - dt.date(today.year, 1, 1) + dt.timedelta(days=1)
    for unit, days in _UNIT_DAYS:
        head = p.removesuffix(unit)
        if head != p and head.isdigit():
            return dt.timedelta(days=int(head) * days)
    raise ValueError(f"unknown yfinance period {period!r}")


#: How far back a `start` may reach, per intraday interval length (seconds).
INTRADAY_REACH: Mapping[int, dt.timedelta] = MappingProxyType(
    {
        60: dt.timedelta(days=29),
        120: dt.timedelta(days=59),
        300: dt.timedelta(days=59),
        900: dt.timedelta(days=59),
        1800: dt.timedelta(days=59),
        5400: dt.timedelta(days=59),
        3600: dt.timedelta(days=729),
    }
)

#: How long after planning a start at the reach floor it is still served (less than the day of slack).
PLAN_GRACE = dt.timedelta(hours=1)

#: The longest `1m` range one request may cover (Yahoo's 8 days, less a day).
MAX_1M_SPAN = dt.timedelta(days=7)


def spans(query: BarsQuery, now: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """The `[start, end)` pieces to request: one, or several `MAX_1M_SPAN` pieces for `1m`.

    Raises:
        ValueError: `start` is older than the interval's reach (the message says by how much).
    """
    end = min(query.end, now) if query.interval_s != DAILY else query.end
    end = end if end > query.start else query.end  # a range still in the future: ask, Yahoo says empty
    reach = INTRADAY_REACH.get(query.interval_s)
    if reach is not None and query.start < now - reach - PLAN_GRACE:
        raise ValueError(
            f"{INTERVALS[query.interval_s]} bars reach back {reach.days} days; start {query.start:%Y-%m-%d} is older"
        )
    if query.interval_s != 60:
        return [(query.start, end)]
    out: list[tuple[dt.datetime, dt.datetime]] = []
    lo = query.start
    while lo < end:
        hi = min(lo + MAX_1M_SPAN, end)
        out.append((lo, hi))
        lo = hi
    return out
