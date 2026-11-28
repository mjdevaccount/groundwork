"""Yahoo's public quote socket (yfinance `AsyncWebSocket`): messages -> `Quote` rows.

yfinance decodes each socket frame (base64 protobuf) into a dict:

    {"id": "ABC", "price": 12.5, "time": "<epoch ms>", "change": 0.2, "change_percent": 1.6,
     "day_volume": "123456", "last_size": "100", "market_hours": 1, ...}

`message_row` turns one into a `Quote` (`last`, `last_size`, `change`, `change_pct`, `volume`,
`session`, `ts_event`; a time of 0 or below is absent); there is no bid, ask or OHLC on this feed, so those stay None. A message
without a symbol or a price is skipped quietly (Yahoo sends them between prints); one whose fields
do not validate is reported to `on_contract_violation` and skipped: one bad message never ends the
stream. Symbols go out under their Yahoo names and come back canonical (`aliases.py`).

`stream_quotes` subscribes and yields rows until the caller stops iterating (it closes the socket
on the way out). yfinance's `listen` reconnects on its own after a dropped socket; how long a
session runs and when to re-subscribe is the caller's policy. The socket comes from yfinance
(extra `yfinance`) unless a `socket` is injected.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from market_ports.adapters._util import dec, require_extra
from market_ports.adapters.yahoo.aliases import from_yahoo, to_yahoo
from market_ports.adapters.yahoo.session import import_vendor
from market_ports.fetcher import Receipt, summarize_validation
from market_ports.hooks import ContractViolationEvent, Hooks
from market_ports.models import Quote

__all__ = ["SESSIONS", "QuoteSocket", "message_row", "stream_quotes"]

#: Yahoo's `market_hours` codes -> `Quote.session`.
SESSIONS: Mapping[int, str] = MappingProxyType({0: "pre", 1: "regular", 2: "post", 3: "extended"})


class QuoteSocket(Protocol):
    """The three operations the stream needs from yfinance's `AsyncWebSocket`."""

    async def subscribe(self, symbols: list[str]) -> None:
        """Ask for `symbols` (Yahoo names)."""

    async def listen(self, message_handler: Callable[[dict[str, Any]], Any]) -> None:
        """Call `message_handler` with every decoded message; runs until cancelled."""

    async def close(self) -> None:
        """Close the socket."""


class _Message(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    id: str | None = None
    price: float | None = None
    time: int | None = None
    change: float | None = None
    change_percent: float | None = None
    day_volume: int | None = Field(default=None, ge=0)
    last_size: int | None = Field(default=None, ge=0)
    market_hours: int | None = None


def message_row(message: Mapping[str, Any], receipt: Receipt) -> Quote | None:
    """One decoded socket message as a `Quote`; None when it carries no symbol or no price.

    Raises:
        pydantic.ValidationError: a field broke the feed's contract (a price that is not a number).
    """
    m = _Message.model_validate(message)
    price = dec(m.price)
    if not m.id or price is None:
        return None
    vendor = m.id.strip().upper()
    return Quote(
        symbol=from_yahoo(vendor),
        vendor_symbol=vendor,
        last=price,
        last_size=m.last_size,
        change=dec(m.change),
        change_pct=dec(m.change_percent),
        volume=m.day_volume,
        session=SESSIONS.get(m.market_hours) if m.market_hours is not None else None,
        ts_event=dt.datetime.fromtimestamp(m.time / 1000, dt.UTC) if m.time and m.time > 0 else None,  # 0: absent
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


def _default_socket() -> QuoteSocket:
    yf = require_extra("yfinance", "yfinance")
    socket: QuoteSocket = yf.AsyncWebSocket(verbose=False)
    return socket


async def stream_quotes(
    symbols: Sequence[str],
    *,
    source: str = "yfinance",
    hooks: Hooks | None = None,
    socket: QuoteSocket | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> AsyncIterator[Quote]:
    """Subscribe to `symbols` (canonical) and yield a `Quote` per priced message.

    Raises:
        Exception: whatever the socket raised while subscribing or listening (yfinance's own
            reconnect handles a dropped connection inside `listen`).
    """
    if socket is None:
        await import_vendor()  # a cold first import must not stall the loop (`session.import_vendor`)
    ws = socket or _default_socket()
    tell = hooks or Hooks()
    now = clock or (lambda: dt.datetime.now(dt.UTC))
    queue: asyncio.Queue[Quote] = asyncio.Queue()

    def handle(message: dict[str, Any]) -> None:
        try:
            row = message_row(message, Receipt(source, now()))
        except ValidationError as exc:
            tell.contract_violation(ContractViolationEvent(source, "stream", summarize_validation(exc)))
            return
        if row is not None:
            queue.put_nowait(row)

    listener: asyncio.Task[None] | None = None
    try:
        await ws.subscribe([to_yahoo(s) for s in symbols])
        listener = asyncio.create_task(ws.listen(handle))
        while True:
            getter = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait({getter, listener}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield getter.result()
                continue
            getter.cancel()
            listener.result()  # raises what the socket raised
            return  # the socket stopped listening without an error
    finally:
        if listener is not None and not listener.done():
            listener.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await listener
        with contextlib.suppress(Exception):
            await ws.close()
