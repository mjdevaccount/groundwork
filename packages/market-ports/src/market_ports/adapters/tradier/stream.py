"""Tradier's market-events WebSocket: session, subscribe, frames -> rows.

1. `POST {base}/markets/events/session` (REST, through the bound context) returns a session id.
2. Connect to the stream URL and send one subscribe message (`subscribe_message`).
3. Every text message holds one or more newline-separated JSON frames (`linebreak: true`);
   each known frame becomes one row (`frame_row`):

   - `trade`    -> `Trade` (price, size, cumulative volume, print time)
   - `timesale` -> `Trade` (with sequence, sale condition, session, cancel/correction flags)
   - `quote`    -> `Quote` (bid/ask and sizes)
   - `summary`  -> `Quote` (session open/high/low/close and previous close)

Tradier sends numbers as JSON numbers or as strings; both validate. A frame of a known type
that fails validation, or a frame of an unknown type, is reported to `on_contract_violation`
and skipped: one bad frame never ends the stream. Types in `IGNORED_TYPES` are skipped quietly.

The stream ends when the socket closes; reconnecting and re-subscribing is the caller's policy.
The socket comes from `websockets` (extra `ws`) unless a `connect` callable is injected.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Any, ClassVar, Literal, Protocol, TypedDict, cast

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from market_ports.adapters.tradier._payloads import Px
from market_ports.adapters.tradier._rows import Finite, epoch_ms
from market_ports.errors import StreamError
from market_ports.fetcher import Receipt, summarize_validation
from market_ports.hooks import ContractViolationEvent, DroppedEvent
from market_ports.http import FetchContext, decode_json
from market_ports.models import Quote, Row, Trade

__all__ = [
    "IGNORED_TYPES",
    "STREAM_URL",
    "Connect",
    "WebSocketLike",
    "frame_row",
    "open_session",
    "stream_rows",
    "subscribe_message",
]

#: Tradier's production market-events socket.
STREAM_URL = "wss://ws.tradier.com/v1/markets/events"
#: Frame types that carry no market data and are skipped without a report.
IGNORED_TYPES = frozenset({"heartbeat"})
#: The frame types requested by default.
DEFAULT_FILTER = ("trade", "quote", "summary", "timesale")


class WebSocketLike(Protocol):
    """The two operations the stream needs from a socket."""

    async def send(self, message: str) -> None:
        """Send one text message."""

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        """Iterate received messages until the socket closes."""
        ...


#: Opens a socket to a URL as an async context manager.
Connect = Callable[[str], AbstractAsyncContextManager[WebSocketLike]]


class _Common(TypedDict):
    symbol: str
    vendor_symbol: str
    source: str
    ts_recv: dt.datetime


class _Frame(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    symbol: str = Field(min_length=1)


class _TradeFrame(_Frame):
    type: Literal["trade"]
    price: Px = None
    size: int | None = None
    cvol: int | None = None
    date: int | None = None


class _TimesaleFrame(_Frame):
    type: Literal["timesale"]
    last: Px = None
    size: int | None = None
    bid: Px = None
    ask: Px = None
    date: int | None = None
    seq: int | None = None
    flag: str | None = None
    session: str | None = None
    cancel: bool = False
    correction: bool = False


class _QuoteFrame(_Frame):
    type: Literal["quote"]
    bid: Px = None
    bidsz: int | None = None
    biddate: int | None = None
    ask: Px = None
    asksz: int | None = None
    askdate: int | None = None


class _SummaryFrame(_Frame):
    type: Literal["summary"]
    open: Px = None
    high: Px = None
    low: Px = None
    close: Px = None
    prevClose: Px = None


_FRAME: TypeAdapter[_TradeFrame | _TimesaleFrame | _QuoteFrame | _SummaryFrame] = TypeAdapter(
    Annotated[_TradeFrame | _TimesaleFrame | _QuoteFrame | _SummaryFrame, Field(discriminator="type")]
)
_KNOWN = frozenset(DEFAULT_FILTER)


def subscribe_message(session_id: str, symbols: Sequence[str], filters: Iterable[str] = DEFAULT_FILTER) -> str:
    """The subscribe payload.

    `advancedDetails` fills timesale sequence/condition/cancel fields; `validOnly: false`
    delivers busted prints flagged rather than dropping them.
    """
    return json.dumps(
        {
            "symbols": list(symbols),
            "sessionid": session_id,
            "filter": list(filters),
            "linebreak": True,
            "validOnly": False,
            "advancedDetails": True,
        }
    )


def frame_row(frame: Any, receipt: Receipt) -> Row | None:
    """One decoded frame -> one row; None for an ignored type.

    Raises:
        pydantic.ValidationError: a known frame type whose fields broke the contract.
        ValueError: an unknown frame type.
    """
    kind = frame.get("type") if isinstance(frame, dict) else None
    if kind in IGNORED_TYPES:
        return None
    if kind not in _KNOWN:
        raise ValueError(f"unknown frame type {kind!r}")
    f = _FRAME.validate_python(frame)
    px = Finite(receipt)
    base: _Common = {
        "symbol": f.symbol.upper(),
        "vendor_symbol": f.symbol,
        "source": receipt.source,
        "ts_recv": receipt.received_at,
    }
    match f:
        case _TradeFrame():
            price = px("price", f.price)
            return Trade(**base, price=price, size=f.size, cumulative_volume=f.cvol, ts_event=epoch_ms(f.date))
        case _TimesaleFrame():
            return Trade(
                **base,
                price=px("price", f.last),
                size=f.size,
                bid=px("bid", f.bid),
                ask=px("ask", f.ask),
                sequence=f.seq,
                condition=f.flag,
                session=f.session,
                cancel=f.cancel,
                correction=f.correction,
                ts_event=epoch_ms(f.date),
            )
        case _QuoteFrame():
            stamps = [t for t in (epoch_ms(f.biddate), epoch_ms(f.askdate)) if t is not None]
            return Quote(
                **base,
                bid=px("bid", f.bid),
                bid_size=f.bidsz,
                ask=px("ask", f.ask),
                ask_size=f.asksz,
                ts_event=max(stamps) if stamps else None,
            )
        case _:  # _SummaryFrame, the last member of the union
            return Quote(
                **base,
                open=px("open", f.open),
                high=px("high", f.high),
                low=px("low", f.low),
                close=px("close", f.close),
                prev_close=px("prev_close", f.prevClose),
            )


async def open_session(ctx: FetchContext, base_url: str) -> str:
    """Create a streaming session through the bound context; return its id.

    Raises:
        StreamError: the vendor answered without a session id.
        VendorError: the request failed.
    """
    headers = {"Authorization": f"Bearer {ctx.credential('token')}", "Accept": "application/json"}
    body = await ctx.post_json(f"{base_url}/markets/events/session", headers=headers)
    session = (body.get("stream") or {}).get("sessionid") if isinstance(body, dict) else None
    if not session:
        raise StreamError(f"{ctx.provider}: the session response carried no stream.sessionid")
    return str(session)


def _default_connect(url: str) -> AbstractAsyncContextManager[WebSocketLike]:
    try:
        from websockets.asyncio.client import connect
    except ImportError as exc:  # pragma: no cover - exercised by the core-only CI leg
        raise ImportError("streaming needs the `ws` extra: pip install 'market-ports[ws]'") from exc
    return cast("AbstractAsyncContextManager[WebSocketLike]", connect(url, max_size=None))


def _report(ctx: FetchContext, detail: str) -> None:
    ctx.hooks.contract_violation(ContractViolationEvent(ctx.provider, "stream", detail))


def _rows(ctx: FetchContext, message: str | bytes) -> Iterable[Row]:
    text = message.decode() if isinstance(message, bytes) else message
    for line in text.splitlines():
        if not line.strip():
            continue
        receipt = Receipt(ctx.provider, ctx.clock())
        try:
            row = frame_row(decode_json(line), receipt)
        except ValidationError as exc:
            _report(ctx, summarize_validation(exc))
            continue
        except ValueError as exc:  # unknown frame type, or a line that is not JSON
            _report(ctx, str(exc)[:200])
            continue
        for reason, count in sorted(receipt.dropped.items()):
            ctx.hooks.dropped(DroppedEvent(ctx.provider, "stream", reason, count))
        if row is not None:
            yield row


async def stream_rows(
    ctx: FetchContext,
    symbols: Sequence[str],
    *,
    base_url: str,
    stream_url: str = STREAM_URL,
    connect: Connect | None = None,
) -> AsyncIterator[Row]:
    """Open a session, subscribe to `symbols`, and yield rows until the socket closes.

    Raises:
        StreamError: no session id, or the socket failed (`OSError` and websockets' errors).
        VendorError: the session request failed.
    """
    session = await open_session(ctx, base_url)
    opener = connect or _default_connect
    try:
        async with opener(stream_url) as ws:
            await ws.send(subscribe_message(session, symbols))
            async for message in ws:
                for row in _rows(ctx, message):
                    yield row
    except (OSError, EOFError) as exc:
        raise StreamError(f"{ctx.provider}: stream socket failed: {type(exc).__name__}") from exc
    except Exception as exc:
        if type(exc).__module__.startswith("websockets"):
            raise StreamError(f"{ctx.provider}: stream socket failed: {type(exc).__name__}") from exc
        raise
