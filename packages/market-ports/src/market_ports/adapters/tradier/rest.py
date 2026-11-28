"""Tradier REST fetchers: quotes, option expirations and option chains (bars: `tradier.bars`).

Every request goes through the bound `FetchContext` (rate budget, retry policy, quota throttle,
hooks) with `Authorization: Bearer <token>` and `Accept: application/json`. The base URL is a
constructor argument so the same fetchers serve production and the sandbox.

Each fetcher takes its capability's common query (`market_ports.queries`); Tradier's own knobs
(`includeAllRoots`, whether to quote the underlying) are fixed when the provider is built.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Literal, override

from pydantic import BaseModel

from market_ports.adapters.tradier._payloads import ChainPayload, ExpirationsBody, QuotePayload, QuotesBody
from market_ports.adapters.tradier._rows import option_quote, quote
from market_ports.adapters.tradier.stream import STREAM_URL, Connect, stream_rows
from market_ports.errors import DeadSymbol
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext
from market_ports.models import ChainSnapshot, Expiration, InstrumentState, InstrumentStatus, Row
from market_ports.queries import ChainQuery, ExpirationsQuery, QuotesQuery

__all__ = [
    "PRODUCTION_URL",
    "SANDBOX_URL",
    "TradierChain",
    "TradierExpirations",
    "TradierQuotes",
    "spot",
]

#: Where `ChainSnapshot.underlying_price` came from.
type SpotSource = Literal["last", "prev_close"]

#: Tradier's production REST root.
PRODUCTION_URL = "https://api.tradier.com/v1"
#: Tradier's sandbox REST root (delayed data, a separate token).
SANDBOX_URL = "https://sandbox.tradier.com/v1"


class _Rest[Q: BaseModel, R: Row](Fetcher[Q, R], abstract=True):
    """Base of the REST fetchers: the base URL and the authenticated GET."""

    def __init__(self, base_url: str = PRODUCTION_URL) -> None:
        self.base_url: str = base_url.rstrip("/")

    async def _get(self, ctx: FetchContext, path: str, params: Mapping[str, Any]) -> Any:
        headers = {"Authorization": f"Bearer {ctx.credential('token')}", "Accept": "application/json"}
        return await ctx.get_json(f"{self.base_url}{path}", params=params, headers=headers)

    async def _expirations(self, ctx: FetchContext, symbol: str, include_all_roots: bool) -> Any:
        params = {"symbol": symbol, "includeAllRoots": str(include_all_roots).lower(), "strikes": "false"}
        return await self._get(ctx, "/markets/options/expirations", params)


class TradierQuotes(_Rest[QuotesQuery, Row]):
    """`QUOTES`: `GET /markets/quotes`, and `stream` over the market-events socket.

    A symbol Tradier lists in `unmatched_symbols` is one it does not know: when that is every
    symbol asked for, the call is a `DeadSymbol`; otherwise each unmatched symbol is an
    `InstrumentStatus` `not_found` beside the others' quotes (a chain asks the next tier for it).
    Streaming lives in `market_ports.adapters.tradier.stream` and needs the `ws` extra unless
    `connect` is injected.

    Args:
        base_url: the REST root.
        stream_url: the market-events socket URL.
        connect: opens a socket (default: `websockets`); inject one to test or to proxy.
    """

    query_model: ClassVar[type[BaseModel]] = QuotesQuery

    def __init__(
        self, base_url: str = PRODUCTION_URL, *, stream_url: str = STREAM_URL, connect: Connect | None = None
    ) -> None:
        super().__init__(base_url)
        self.stream_url: str = stream_url
        self.connect: Connect | None = connect

    def stream(self, query: QuotesQuery, ctx: FetchContext) -> AsyncIterator[Row]:
        """`Trade` and `Quote` rows for `query.symbols` as Tradier pushes them, until the socket closes."""
        return stream_rows(ctx, query.symbols, base_url=self.base_url, stream_url=self.stream_url, connect=self.connect)

    @override
    async def extract(self, query: QuotesQuery, ctx: FetchContext) -> Any:
        return await self._get(ctx, "/markets/quotes", {"symbols": ",".join(query.symbols), "greeks": "false"})

    @override
    def transform(self, query: QuotesQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        body = QuotesBody.model_validate(data)
        rows: list[Row] = [quote(q, receipt) for q in (body.quotes.quote if body.quotes else [])]
        listed = body.quotes.unmatched_symbols if body.quotes else None
        names = listed.symbol if listed else []
        dead = [s for s in query.symbols if any(_names_it(s, n) for n in names)]
        if dead and not rows and len(dead) == len(query.symbols):
            raise DeadSymbol(receipt.source, ",".join(dead), f"Tradier knows no symbol {', '.join(dead)}")
        return rows + [_unmatched(s, receipt) for s in dead]


def _names_it(asked: str, listed: str | int | float | Decimal) -> bool:
    """Whether `listed`, one entry of `unmatched_symbols`, is the symbol we `asked` for.

    Tradier lists a name that reads as a number as that number (`1E5` comes back `100000.0`), so
    a number is compared by value; text is compared as text.
    """
    if isinstance(listed, str):
        return asked == listed.upper()
    try:
        return Decimal(asked) == listed
    except InvalidOperation:  # `asked` is not a number at all, or is a signalling NaN
        return False


def _unmatched(symbol: str, receipt: Receipt) -> InstrumentStatus:
    return InstrumentStatus(
        symbol=symbol,
        vendor_symbol=symbol,
        state=InstrumentState.NOT_FOUND,
        detail="Tradier listed the symbol in unmatched_symbols",
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


class TradierExpirations(_Rest[ExpirationsQuery, Expiration]):
    """`OPTION_EXPIRATIONS`: `GET /markets/options/expirations`, sorted ascending.

    Args:
        base_url: the REST root.
        include_all_roots: include non-standard roots (weekly or PM-settled series).
    """

    query_model: ClassVar[type[BaseModel]] = ExpirationsQuery

    def __init__(self, base_url: str = PRODUCTION_URL, *, include_all_roots: bool = True) -> None:
        super().__init__(base_url)
        self.include_all_roots: bool = include_all_roots

    @override
    async def extract(self, query: ExpirationsQuery, ctx: FetchContext) -> Any:
        return await self._expirations(ctx, query.symbol, self.include_all_roots)

    @override
    def transform(self, query: ExpirationsQuery, data: Any, receipt: Receipt) -> Sequence[Expiration]:
        body = ExpirationsBody.model_validate(data)
        dates = sorted(set(body.expirations.date)) if body.expirations else []
        return [
            Expiration(underlying=query.symbol, expiry=d, source=receipt.source, ts_recv=receipt.received_at)
            for d in dates
        ]


def spot(body: QuotesBody | None, symbol: str) -> tuple[Decimal | None, SpotSource | None]:
    """The underlying's price in a quotes body and where it came from: `last`, else `close`.

    Tradier sends `close` when there has been no trade this session to report as `last`: it is the
    latest session's close, the prior session's from the snapshot's point of view, so it is marked
    `prev_close` (`ChainSnapshot.underlying_price_source`). No quote for `symbol` is `(None, None)`.
    """
    quotes: list[QuotePayload] = body.quotes.quote if body is not None and body.quotes is not None else []
    for q in quotes:
        if q.symbol.upper() != symbol:
            continue
        if q.last is not None:
            return q.last, "last"
        if q.close is not None:
            return q.close, "prev_close"
    return None, None


class TradierChain(_Rest[ChainQuery, ChainSnapshot]):
    """`OPTION_CHAIN`: `GET /markets/options/chains?greeks=true`, one `ChainSnapshot`.

    `ChainQuery.expiration` None asks `/markets/options/expirations` first and takes the nearest
    listed. The raw payload `extract` returns (and recorded cases hold) is
    `{"quote": <quotes body or null>, "chains": [{"expiration": "<date>", "body": <chain body>}]}`;
    an expiration whose chain is empty (`options: null`) produces no snapshot.

    Args:
        base_url: the REST root.
        underlying_price: also quote the underlying (one more request) and stamp its price on the
            snapshot, with `underlying_price_source` saying which field it was.
        include_all_roots: as `TradierExpirations`, for picking the nearest expiration.
    """

    query_model: ClassVar[type[BaseModel]] = ChainQuery

    def __init__(
        self, base_url: str = PRODUCTION_URL, *, underlying_price: bool = True, include_all_roots: bool = True
    ) -> None:
        super().__init__(base_url)
        self.underlying_price: bool = underlying_price
        self.include_all_roots: bool = include_all_roots

    @override
    async def extract(self, query: ChainQuery, ctx: FetchContext) -> Any:
        expiry = query.expiration
        if expiry is None:
            listed = ExpirationsBody.model_validate(await self._expirations(ctx, query.symbol, self.include_all_roots))
            dates = sorted(listed.expirations.date) if listed.expirations else []
            if not dates:
                return {"quote": None, "chains": []}
            expiry = dates[0]
        quoted = None
        if self.underlying_price:
            quoted = await self._get(ctx, "/markets/quotes", {"symbols": query.symbol, "greeks": "false"})
        params = {"symbol": query.symbol, "expiration": expiry.isoformat(), "greeks": "true"}
        body = await self._get(ctx, "/markets/options/chains", params)
        return {"quote": quoted, "chains": [{"expiration": expiry.isoformat(), "body": body}]}

    @override
    def transform(self, query: ChainQuery, data: Any, receipt: Receipt) -> Sequence[ChainSnapshot]:
        payload = ChainPayload.model_validate(data)
        price, source = spot(payload.quote, query.symbol)
        return [
            ChainSnapshot(
                underlying=query.symbol,
                expiry=item.expiration,
                underlying_price=price,
                underlying_price_source=source,
                quotes=tuple(option_quote(o, query.symbol, item.expiration, receipt) for o in item.body.options.option),
                source=receipt.source,
                ts_recv=receipt.received_at,
            )
            for item in payload.chains
            if item.body.options is not None and item.body.options.option
        ]
