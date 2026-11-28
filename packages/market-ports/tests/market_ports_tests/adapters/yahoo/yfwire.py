"""Yahoo's chart answers replayed under yfinance: curl_cffi responses stubbed by URL.

Shared by the yfinance tests and the cross-vendor chain tests. The answers in `wire/chart.json`
were recorded from Yahoo on 2026-11-11.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import curl_cffi.requests as curl

from market_ports import BarsQuery

__all__ = ["NOW", "WEEK", "WIRE", "Stub", "Wire", "fresh_week", "recorded"]

WEEK = BarsQuery.daily(["AAPL"], dt.date(2026, 11, 2), dt.date(2026, 11, 7))  # what `week` answered
WIRE = json.loads((Path(__file__).parent / "wire" / "chart.json").read_text(encoding="utf-8"))["answers"]
NOW = dt.datetime(2026, 11, 11, 15, 0, tzinfo=dt.UTC)
_windows = iter(range(1000))


def fresh_week(symbols: list[str]) -> BarsQuery:
    """A window no earlier test asked for: yfinance caches past-window answers per process."""
    start = dt.date(2001, 1, 1) + dt.timedelta(days=7 * next(_windows))
    return BarsQuery.daily(symbols, start, start + dt.timedelta(days=5))


class Stub:
    """What yfinance reads of a curl_cffi response."""

    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.content = self.text.encode()
        self.headers: dict[str, str] = {}
        self.cookies: dict[str, str] = {}
        self.url = ""

    def json(self) -> Any:
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise curl.exceptions.HTTPError(f"HTTP Error {self.status_code}", response=self)


class Wire:
    """Answers every request yfinance sends by URL: chart -> `chart`, crumb -> a token, else 404."""

    def __init__(self, chart: Callable[[dict[str, Any]], Stub]) -> None:
        self.chart = chart
        self.sent: list[str] = []

    def __call__(self, session: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Stub:
        self.sent.append(url)
        if "/v8/finance/chart/" in url:
            return self.chart(dict(kwargs.get("params") or {}))
        if "getcrumb" in url:
            return Stub(200, "crumb-token")
        return Stub(404, {"finance": {"result": None, "error": {"code": "Not Found"}}})


def recorded(name: str) -> Callable[[dict[str, Any]], Stub]:
    return lambda _: Stub(WIRE[name]["status"], WIRE[name]["body"])
