"""The market-events stream: session, subscribe, frames -> rows, drift reported, socket errors.

Frame shapes are the vendor's as a production streamer decodes them: numerics as numbers or
strings, epoch-ms dates.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import httpx
import pytest

from market_ports import Capability, Hooks, Quote, StreamError, Trade, VendorError
from market_ports.adapters.tradier import TRADIER, tradier_provider
from market_ports.adapters.tradier import stream as stream_module
from market_ports.adapters.tradier.stream import frame_row, stream_rows, subscribe_message
from market_ports.fetcher import Receipt
from market_ports.hooks import ContractViolationEvent, DroppedEvent
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0

TOKEN = "test-token-not-real"
SESSION = {"stream": {"url": "wss://stream.invalid/v1/markets/events", "sessionid": "s-123"}}
MS = 1893596400000  # 2030-01-02T15:00:00Z
AT = dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC)


class FakeSocket:
    def __init__(self, messages: list[str | bytes], fail: BaseException | None = None) -> None:
        self.messages = messages
        self.sent: list[str] = []
        self.fail = fail

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def __aiter__(self) -> AsyncIterator[str | bytes]:
        for m in self.messages:
            yield m
        if self.fail is not None:
            raise self.fail


def _connector(sock: FakeSocket, urls: list[str]) -> Any:
    @asynccontextmanager
    async def connect(url: str) -> AsyncIterator[FakeSocket]:
        urls.append(url)
        yield sock

    return connect


def _frames(*frames: dict[str, Any]) -> str:
    return "\n".join(json.dumps(f) for f in frames) + "\n"


def _bound(
    sock: FakeSocket, urls: list[str], session: object = SESSION, **hooks: Any
) -> tuple[Any, list[httpx.Request]]:
    client, rec = replay_client({("POST", "/v1/markets/events/session"): session})
    provider = tradier_provider(stream_url="wss://stream.invalid/v1/markets/events", connect=_connector(sock, urls))
    return provider.bind(
        credentials={"token": TOKEN}, client=client, hooks=Hooks(**hooks), clock=lambda: T0
    ), rec.requests


async def _collect(it: AsyncIterator[Any]) -> list[Any]:
    return [row async for row in it]


async def test_session_subscribe_and_every_frame_type() -> None:
    sock = FakeSocket(
        [
            _frames(
                {"type": "trade", "symbol": "ABC", "price": "10.25", "size": "100", "cvol": "123456", "date": str(MS)},
                {
                    "type": "quote",
                    "symbol": "ABC",
                    "bid": 10.24,
                    "bidsz": 3,
                    "biddate": MS - 1000,
                    "ask": 10.26,
                    "asksz": 5,
                    "askdate": MS,
                },
            ),
            _frames({"type": "heartbeat"}).encode(),
            _frames(
                {
                    "type": "summary",
                    "symbol": "ABC",
                    "open": "10",
                    "high": "10.5",
                    "low": "9.9",
                    "close": None,
                    "prevClose": "9.95",
                },
                {
                    "type": "timesale",
                    "symbol": "ABC300118C00010000",
                    "last": "0.55",
                    "size": "2",
                    "bid": "0.5",
                    "ask": "0.6",
                    "date": str(MS),
                    "seq": 42,
                    "flag": "I",
                    "session": "normal",
                    "cancel": False,
                    "correction": True,
                },
            ),
        ]
    )
    urls: list[str] = []
    bound, requests = _bound(sock, urls)
    rows = await _collect(bound.stream(Capability.QUOTES, {"symbols": ["abc", "ABC300118C00010000"]}))

    assert [(r.method, r.url.path, r.headers["Authorization"]) for r in requests] == [
        ("POST", "/v1/markets/events/session", f"Bearer {TOKEN}")
    ]
    assert urls == ["wss://stream.invalid/v1/markets/events"]
    assert [json.loads(m) for m in sock.sent] == [
        {
            "symbols": ["ABC", "ABC300118C00010000"],
            "sessionid": "s-123",
            "filter": ["trade", "quote", "summary", "timesale"],
            "linebreak": True,
            "validOnly": False,
            "advancedDetails": True,
        }
    ]
    common = {"source": "tradier", "ts_recv": T0}
    assert rows == [
        Trade(
            symbol="ABC",
            vendor_symbol="ABC",
            price=Decimal("10.25"),
            size=100,
            cumulative_volume=123456,
            ts_event=AT,
            **common,
        ),
        Quote(
            symbol="ABC",
            vendor_symbol="ABC",
            bid=Decimal("10.24"),
            bid_size=3,
            ask=Decimal("10.26"),
            ask_size=5,
            ts_event=AT,
            **common,
        ),
        Quote(
            symbol="ABC",
            vendor_symbol="ABC",
            open=Decimal(10),
            high=Decimal("10.5"),
            low=Decimal("9.9"),
            prev_close=Decimal("9.95"),
            **common,
        ),
        Trade(
            symbol="ABC300118C00010000",
            vendor_symbol="ABC300118C00010000",
            price=Decimal("0.55"),
            size=2,
            bid=Decimal("0.5"),
            ask=Decimal("0.6"),
            sequence=42,
            condition="I",
            session="normal",
            correction=True,
            ts_event=AT,
            **common,
        ),
    ]


async def test_bad_and_unknown_frames_are_reported_and_skipped() -> None:
    seen: list[ContractViolationEvent] = []
    sock = FakeSocket(
        [
            "not json\n",
            _frames({"type": "error", "message": "x"}),
            _frames({"type": "trade", "symbol": "ABC", "price": "n/a"}),
            "\n\n",
            _frames({"type": "quote", "symbol": "ABC", "bid": 1, "ask": 2}),
        ]
    )
    bound, _ = _bound(sock, [], on_contract_violation=seen.append)
    rows = await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))
    assert [type(r).__name__ for r in rows] == ["Quote"]
    assert rows[0].ts_event is None
    assert [e.capability for e in seen] == ["stream"] * 3
    assert "unknown frame type 'error'" in seen[1].detail and "price" in seen[2].detail


async def test_no_session_id_is_a_stream_error() -> None:
    bound, _ = _bound(FakeSocket([]), [], session={"stream": None})
    with pytest.raises(StreamError, match="sessionid"):
        await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))


async def test_a_refused_session_is_a_vendor_error() -> None:
    bound, _ = _bound(FakeSocket([]), [], session=httpx.Response(401))
    with pytest.raises(VendorError):
        await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))


@pytest.mark.parametrize("fail", [ConnectionResetError("reset"), EOFError()])
async def test_a_failed_socket_is_a_stream_error(fail: BaseException) -> None:
    bound, _ = _bound(FakeSocket([_frames({"type": "quote", "symbol": "ABC", "bid": 1})], fail=fail), [])
    got: list[Any] = []
    with pytest.raises(StreamError, match=type(fail).__name__):  # noqa: PT012 -- the stream yields, then fails
        async for row in bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}):
            got.append(row)
    assert len(got) == 1


async def test_a_websockets_error_is_a_stream_error_and_others_propagate() -> None:
    from websockets.exceptions import ConnectionClosedError

    bound, _ = _bound(FakeSocket([], fail=ConnectionClosedError(None, None)), [])
    with pytest.raises(StreamError, match="ConnectionClosedError"):
        await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))
    bound, _ = _bound(FakeSocket([], fail=RuntimeError("caller bug")), [])
    with pytest.raises(RuntimeError, match="caller bug"):
        await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))


async def test_the_default_connect_uses_websockets(monkeypatch: pytest.MonkeyPatch) -> None:
    import websockets.asyncio.client as wsc

    sock = FakeSocket([_frames({"type": "summary", "symbol": "ABC", "open": 1})])
    calls: list[tuple[str, dict[str, Any]]] = []

    @asynccontextmanager
    async def fake(url: str, **kw: Any) -> AsyncIterator[FakeSocket]:
        calls.append((url, kw))
        yield sock

    monkeypatch.setattr(wsc, "connect", fake)
    client, _ = replay_client({("POST", "/v1/markets/events/session"): SESSION})
    bound = TRADIER.bind(credentials={"token": TOKEN}, client=client, clock=lambda: T0)
    rows = await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))
    assert calls == [("wss://ws.tradier.com/v1/markets/events", {"max_size": None})]
    assert len(rows) == 1


async def test_a_nan_in_a_frame_nulls_that_field_and_is_counted() -> None:
    dropped: list[DroppedEvent] = []
    refused: list[ContractViolationEvent] = []
    sock = FakeSocket(
        [
            '{"type":"quote","symbol":"ABC","bid":NaN,"ask":2}\n',
            '{"type":"summary","symbol":"ABC","open":"NaN","high":3,"low":1,"close":2,"prevClose":"Infinity"}\n',
            '{"type":"timesale","symbol":"ABC","last":NaN,"bid":1,"ask":2,"size":5}\n',
        ]
    )
    bound, _ = _bound(sock, [], on_dropped=dropped.append, on_contract_violation=refused.append)
    quote, summary, print_ = await _collect(bound.stream(Capability.QUOTES, {"symbols": ["ABC"]}))
    assert (quote.bid, quote.ask) == (None, Decimal(2))
    assert (summary.open, summary.high, summary.prev_close) == (None, Decimal(3), None)
    assert (print_.price, print_.bid, print_.size) == (None, Decimal(1), 5)
    assert refused == []
    assert [(e.capability, e.reason, e.count) for e in dropped] == [
        ("stream", "out_of_range:bid", 1),
        ("stream", "out_of_range:open", 1),
        ("stream", "out_of_range:prev_close", 1),
        ("stream", "out_of_range:price", 1),
    ]


def test_frame_row_and_subscribe_message_are_pure() -> None:
    receipt = Receipt("tradier", T0)
    assert frame_row({"type": "heartbeat"}, receipt) is None
    with pytest.raises(ValueError, match="unknown frame type None"):
        frame_row(["not", "a", "frame"], receipt)
    assert json.loads(subscribe_message("s", ["A"], ["quote"]))["filter"] == ["quote"]


async def test_stream_rows_directly() -> None:
    sock = FakeSocket([_frames({"type": "quote", "symbol": "ABC", "bid": 1})])
    bound, _ = _bound(sock, [])
    rows = await _collect(
        stream_rows(bound.context, ["ABC"], base_url="https://api.tradier.com/v1", connect=_connector(sock, []))
    )
    assert rows[0].bid == Decimal(1)


def test_streaming_without_the_ws_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "websockets.asyncio.client", None)  # None in sys.modules: import raises
    with pytest.raises(ImportError, match=r"needs the `ws` extra"):
        stream_module._default_connect("wss://stream.invalid/v1/markets/events")
