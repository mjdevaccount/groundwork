"""The Yahoo quote stream over a scripted socket, and the seedable timezone cache."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from market_ports import Hooks, Quote, Receipt
from market_ports.adapters.yahoo import stream, tzcache
from market_ports.adapters.yahoo.stream import message_row, stream_quotes
from market_ports.hooks import ContractViolationEvent

NOW = dt.datetime(2026, 11, 27, 15, 0, tzinfo=dt.UTC)
TICK = {
    "id": "^VIX",
    "price": 17.25,
    "time": "1764255600000",
    "change": -0.5,
    "change_percent": -2.8,
    "day_volume": "0",
    "last_size": "100",
    "market_hours": 1,
}


class Socket:
    """Plays `messages` to the handler, then ends (or raises `end`)."""

    def __init__(self, messages: list[dict[str, Any]], end: BaseException | None = None, hold: bool = False) -> None:
        self.messages, self.end, self.hold = messages, end, hold
        self.subscribed: list[str] = []
        self.closed = False

    async def subscribe(self, symbols: list[str]) -> None:
        self.subscribed = symbols

    async def listen(self, message_handler: Callable[[dict[str, Any]], Any]) -> None:
        for m in self.messages:
            message_handler(m)
            await asyncio.sleep(0)
        if self.hold:
            await asyncio.Event().wait()
        if self.end is not None:
            raise self.end

    async def close(self) -> None:
        self.closed = True


def test_a_message_is_a_quote_under_the_canonical_symbol() -> None:
    q = message_row(TICK, Receipt("yfinance", NOW))
    assert q is not None and q.symbol == "VIX" and q.vendor_symbol == "^VIX"
    assert q.last == Decimal("17.25") and q.change_pct == Decimal("-2.8") and q.volume == 0
    assert q.session == "regular" and q.last_size == 100
    assert q.ts_event == dt.datetime.fromtimestamp(1764255600, dt.UTC)
    assert q.bid is None and q.ask is None


@pytest.mark.parametrize(
    "message",
    [{"price": 1.0}, {"id": "ABC"}, {"id": "ABC", "price": float("nan")}, {"error": "decode", "raw_base64": "x"}],
)
def test_a_message_without_a_symbol_or_a_price_is_skipped(message: dict[str, Any]) -> None:
    assert message_row(message, Receipt("yfinance", NOW)) is None


def test_unknown_session_codes_and_non_finite_changes_are_none() -> None:
    q = message_row(
        {"id": "ABC", "price": 2, "market_hours": 9, "change": float("inf"), "time": "-1000"}, Receipt("y", NOW)
    )
    assert q is not None and q.session is None and q.change is None and q.ts_event is None


async def _collect(socket: Socket, hooks: Hooks | None = None) -> list[Quote]:
    return [q async for q in stream_quotes(["VIX", "ABC"], socket=socket, hooks=hooks, clock=lambda: NOW)]


async def test_the_stream_yields_priced_messages_reports_bad_ones_and_closes() -> None:
    violations: list[ContractViolationEvent] = []
    sock = Socket([TICK, {"id": "ABC"}, {"id": "ABC", "price": "not a number"}, {**TICK, "id": "ABC"}])
    rows = await _collect(sock, Hooks(on_contract_violation=violations.append))
    assert [r.symbol for r in rows] == ["VIX", "ABC"]
    assert sock.subscribed == ["^VIX", "ABC"] and sock.closed
    assert len(violations) == 1 and violations[0].capability == "stream"


async def test_a_socket_error_reaches_the_caller_and_the_socket_is_closed() -> None:
    sock = Socket([TICK], end=OSError("socket gone"))
    with pytest.raises(OSError, match="gone"):
        await _collect(sock)
    assert sock.closed


async def test_a_caller_that_stops_early_cancels_the_listener() -> None:
    sock = Socket([TICK, TICK], hold=True)
    gen = stream_quotes(["VIX"], socket=sock, clock=lambda: NOW)
    first = await anext(gen)
    await gen.aclose()
    assert first.symbol == "VIX" and sock.closed


def test_the_default_socket_is_yfinance_s() -> None:
    assert type(stream._default_socket()).__name__ == "AsyncWebSocket"


def test_zones_seed_evict_and_read_back() -> None:
    assert tzcache.seed_zones({"AAA": "America/New_York", "BBB": "Europe/London"}) == 2
    assert tzcache.seed_zones({"AAA": "America/New_York"}, evict=["BBB", "AAA"]) == 1  # AAA kept: it is known
    assert tzcache.cached_zones(["AAA", "BBB", "CCC"]) == {"AAA": "America/New_York"}
    assert tzcache.seed_zones({}) == 0
