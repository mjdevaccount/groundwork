"""A process's first fetch imports yfinance (pandas, numpy, curl_cffi) on a worker thread, not the loop.

The cold import is simulated: `_util.import_module` is wrapped so the FIRST import of each name
sleeps, as a real cold import takes seconds, and records the thread it ran on. A heartbeat task
ticks on the loop meanwhile; its longest gap is how long the loop was stalled.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from importlib import import_module
from typing import Any

import pytest

from market_ports import Capability
from market_ports.adapters import _util
from market_ports.adapters.yahoo import session, stream, yfinance_provider
from market_ports.adapters.yahoo.session import VENDOR_MODULES, import_vendor
from market_ports_tests.adapters.yahoo.test_stream_tz import TICK, Socket
from market_ports_tests.adapters.yahoo.yfwire import NOW, WEEK, recorded

DELAY = 0.4  # one cold module; the loop is "stalled" if a heartbeat gap reaches it
TICK_S = 0.01


class SlowImports:
    """`import_module` whose first call per name sleeps `DELAY`, recording which thread made it."""

    def __init__(self, *, missing: str | None = None) -> None:
        self.missing = missing
        self.cold: list[tuple[str, int]] = []
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def __call__(self, name: str) -> Any:
        if name == self.missing:
            raise ImportError(f"No module named {name!r}")
        with self._lock:
            first = name not in self._seen
            self._seen.add(name)
        if first:
            self.cold.append((name, threading.get_ident()))
            time.sleep(DELAY)
        return import_module(name)


@pytest.fixture
def cold(monkeypatch: pytest.MonkeyPatch) -> SlowImports:
    """A process that has not imported the vendor yet."""
    slow = SlowImports()
    monkeypatch.setattr(session, "_IMPORTED", threading.Event())
    monkeypatch.setattr(_util, "import_module", slow)
    return slow


async def _longest_gap(work: Callable[[], Awaitable[Any]]) -> float:
    """Run `work` beside a heartbeat; the longest the heartbeat went without ticking."""
    gaps: list[float] = []
    done = asyncio.Event()

    async def beat() -> None:
        last = time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(TICK_S)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    heart = asyncio.create_task(beat())
    await asyncio.sleep(TICK_S * 3)
    try:
        await work()
    finally:
        done.set()
        await heart
    return max(gaps)


async def _into(sink: list[Any], rows: Awaitable[Any]) -> None:
    sink.extend(await rows)


async def test_a_cold_first_fetch_imports_off_the_loop_and_the_heartbeat_keeps_ticking(
    cold: SlowImports, wire: Any
) -> None:
    wire(recorded("week"))
    loop_thread = threading.get_ident()
    rows: list[Any] = []
    async with yfinance_provider().bind(clock=lambda: NOW) as bound:  # bind is sync work; timed: the fetch
        gap = await _longest_gap(lambda: _into(rows, bound.fetch(Capability.BARS_DAILY, WEEK.model_dump())))
    assert len(rows) == 5
    assert all(thread != loop_thread for _, thread in cold.cold), "a cold import ran on the loop"
    assert gap < DELAY * 0.6, f"the loop stalled {gap:.3f}s"
    assert {name for name, _ in cold.cold} >= set(VENDOR_MODULES)


async def test_the_heartbeat_does_see_a_cold_import_made_on_the_loop(cold: SlowImports) -> None:
    """The other direction: the same harness catches the stall this module exists to prevent."""

    async def on_the_loop() -> None:
        _util.require_extra("yfinance", "yfinance")

    assert await _longest_gap(on_the_loop) >= DELAY * 0.9


async def test_concurrent_cold_callers_import_each_module_once(cold: SlowImports) -> None:
    gap = await _longest_gap(lambda: asyncio.gather(*(import_vendor() for _ in range(4))))
    assert sorted(name for name, _ in cold.cold) == sorted(VENDOR_MODULES)
    assert gap < DELAY * 0.6
    before = len(cold.cold)
    await import_vendor()  # warm: no thread, no import
    assert len(cold.cold) == before


async def test_a_missing_extra_raises_naming_it_and_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "_IMPORTED", threading.Event())
    monkeypatch.setattr(_util, "import_module", SlowImports(missing="curl_cffi.requests"))
    for _ in range(2):
        with pytest.raises(ImportError, match=r"market-ports\[yfinance\]"):
            await import_vendor()
    assert not session._IMPORTED.is_set()


async def test_the_stream_s_default_socket_is_built_after_an_off_loop_import(
    cold: SlowImports, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    monkeypatch.setattr(stream, "_default_socket", lambda: Socket([TICK]))
    quotes: list[Any] = []

    async def listen() -> None:
        quotes.extend([q async for q in stream.stream_quotes(["VIX"], clock=lambda: NOW)])

    gap = await _longest_gap(listen)
    assert [q.symbol for q in quotes] == ["VIX"]
    assert cold.cold and all(thread != loop_thread for _, thread in cold.cold)
    assert gap < DELAY * 0.6
