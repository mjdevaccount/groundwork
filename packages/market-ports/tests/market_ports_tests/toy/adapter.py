"""A toy vendor adapter: the smallest thing that uses every piece the way a real adapter does.

Vendor shape (invented): GET {BASE}/v0/quotes?symbols=A,B ->
    {"data": [{"sym": "A", "bid": 1.0, "ask": 1.1, "px": 1.05, "t": 1893596400}, ...]}
`t` is epoch seconds (0 or absent = no trade time). GET {BASE}/v0/bars?symbol=A&from=..&to=.. ->
    {"bars": [{"d": "2030-01-02", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100}]}
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict

from market_ports import (
    Adjustment,
    Bar,
    BarsQuery,
    Capability,
    FetchContext,
    Fetcher,
    Provider,
    Quote,
    QuotesQuery,
    Receipt,
)
from market_ports.registry import hookimpl

BASE = "https://toy.invalid"


class _ToyQuote(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sym: str
    bid: Decimal | None = None
    ask: Decimal | None = None
    px: Decimal | None = None
    t: int | None = None


class _ToyQuotes(BaseModel):
    data: list[_ToyQuote]


class ToyQuotes(Fetcher[QuotesQuery, Quote]):
    query_model = QuotesQuery

    async def extract(self, query: QuotesQuery, ctx: FetchContext) -> Any:
        return await ctx.get_json(
            f"{BASE}/v0/quotes",
            params={"symbols": ",".join(query.symbols)},
            headers={"Authorization": f"Bearer {ctx.credential('token')}"},
        )

    def transform(self, query: QuotesQuery, data: Any, receipt: Receipt) -> Sequence[Quote]:
        body = _ToyQuotes.model_validate(data)
        return [
            Quote(
                symbol=q.sym,
                vendor_symbol=q.sym,
                bid=q.bid,
                ask=q.ask,
                last=q.px,
                ts_event=dt.datetime.fromtimestamp(q.t, dt.UTC) if q.t else None,
                source=receipt.source,
                ts_recv=receipt.received_at,
            )
            for q in body.data
        ]


class ToyBars(Fetcher[BarsQuery, Bar]):
    """One symbol per request; the vendor's `to` is inclusive, so `end` is converted."""

    query_model = BarsQuery
    basis = Adjustment.RAW

    async def extract(self, query: BarsQuery, ctx: FetchContext) -> Any:
        out = {}
        for symbol in query.symbols:
            to = query.end_date - dt.timedelta(days=1)
            params = {"symbol": symbol, "from": query.start_date.isoformat(), "to": to.isoformat()}
            out[symbol] = await ctx.get_json(f"{BASE}/v0/bars", params=params)
        return out

    def transform(self, query: BarsQuery, data: Any, receipt: Receipt) -> Sequence[Bar]:
        out = []
        for symbol, body in data.items():
            out += _bars(query, symbol, body, receipt)
        return out


def _bars(query: BarsQuery, symbol: str, body: Any, receipt: Receipt) -> list[Bar]:
    out = []
    for b in body.get("bars") or []:
        day = dt.date.fromisoformat(b["d"])
        ts = dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
        if query.contains(ts):
            out.append(
                Bar(
                    symbol=symbol,
                    vendor_symbol=symbol,
                    interval_s=86400,
                    ts_event=ts,
                    trade_date=day,
                    adjustment=Adjustment.RAW,
                    open=b.get("o"),
                    high=b.get("h"),
                    low=b.get("l"),
                    close=b.get("c"),
                    volume=b.get("v"),
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
    return out


TOY = Provider(
    name="toy",
    credential_names=("token",),
    has={Capability.QUOTES: ToyQuotes(), Capability.BARS_DAILY: ToyBars()},
    description="an invented vendor for tests",
)
TOY_BACKUP = Provider(name="toy_backup", credential_names=("token",), has={Capability.QUOTES: ToyQuotes()})


@hookimpl
def register_providers(register: Any) -> None:
    register(TOY)
    register(TOY_BACKUP)
