"""LoopLagMonitor: the sampler sees a held loop, the watcher names the holder, readings stay honest."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import pytest

from platform_kit.daemon.gauges import Gauge, Total
from platform_kit.daemon.loop_lag import LagSnapshot, LagTrackingMiddleware, LoopLagMonitor, Stall


def _hold_the_loop(seconds: float) -> None:
    """CPU-bound work run inline on the loop: the shape this module exists to see."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass


async def _settle(monitor: LoopLagMonitor, samples: int = 3) -> None:
    """Let the sampler take a few samples (the first sleep must start before a hold counts)."""
    target = monitor.snapshot().samples + samples
    for _ in range(200):
        if monitor.snapshot().samples >= target:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("sampler took no samples")


async def test_a_held_loop_is_a_stall_named_while_held() -> None:
    stalls: list[Stall] = []
    m = LoopLagMonitor(interval_s=0.05, stall_s=0.2, window_s=30, on_stall=stalls.append)
    m.start()
    await _settle(m)
    with m.track("POST /run/fit"):
        _hold_the_loop(0.6)
        await _settle(m, 1)
    snap = m.snapshot()
    await m.stop()

    assert snap.running is True
    assert snap.stalls == 1
    assert snap.window_max_s is not None and snap.window_max_s >= 0.45
    assert snap.stalled_s >= 0.45
    [stall] = stalls
    assert stall.lag_s == pytest.approx(snap.window_max_s)
    assert stall.caught_while_held is True
    assert stall.stack is not None and "_hold_the_loop" in stall.stack  # the innermost frames ARE the holder
    assert stall.in_flight and stall.in_flight[0].startswith("POST /run/fit (")


async def test_without_the_watcher_the_stall_is_counted_but_unnamed() -> None:
    stalls: list[Stall] = []
    m = LoopLagMonitor(interval_s=0.05, stall_s=0.2, watch=False, on_stall=stalls.append)
    m.start()
    await _settle(m)
    _hold_the_loop(0.4)
    await _settle(m, 1)
    await m.stop()
    [stall] = stalls
    assert stall.caught_while_held is False
    assert stall.stack is None
    assert stall.in_flight == ()


async def test_a_quiet_loop_has_no_stall() -> None:
    m = LoopLagMonitor(interval_s=0.02, stall_s=0.5)
    m.start()
    await _settle(m, 10)
    snap = m.snapshot()
    await m.stop()
    assert snap.stalls == 0 and snap.stalled_s == 0.0
    assert snap.last_s is not None and snap.window_max_s is not None
    assert 0.0 <= snap.window_max_s < 0.5


async def test_the_window_maximum_forgets_but_the_counters_do_not() -> None:
    m = LoopLagMonitor(interval_s=0.02, stall_s=0.1, window_s=0.3)
    m.start()
    await _settle(m)
    _hold_the_loop(0.25)
    await _settle(m, 1)
    assert (m.snapshot().window_max_s or 0) >= 0.1
    await asyncio.sleep(0.5)
    snap = m.snapshot()
    await m.stop()
    assert snap.window_max_s is not None and snap.window_max_s < 0.1
    assert snap.stalls == 1


async def test_a_raising_hook_is_counted_and_the_sampler_keeps_going(caplog: pytest.LogCaptureFixture) -> None:
    def boom(_: Stall) -> None:
        raise RuntimeError("hook")

    m = LoopLagMonitor(interval_s=0.02, stall_s=0.1, on_stall=boom)
    m.start()
    await _settle(m)
    with caplog.at_level(logging.WARNING, logger="platform_kit.daemon.loop_lag"):
        _hold_the_loop(0.2)
        await _settle(m, 1)
        _hold_the_loop(0.2)
        await _settle(m, 3)
    snap = m.snapshot()
    await m.stop()
    assert snap.stalls == 2 and snap.on_stall_failures == 2
    assert len([r for r in caplog.records if "on_stall" in r.getMessage()]) == 1  # the first, once


async def test_unknown_before_the_first_sample_and_after_a_stopped_window() -> None:
    m = LoopLagMonitor(interval_s=0.02, window_s=0.1)
    snap = m.snapshot()
    assert snap.running is False and snap.last_s is None and snap.window_max_s is None
    m.start()
    assert m.start() is m.start()  # idempotent while live
    await _settle(m)
    await m.stop()
    await m.stop()  # a second stop is a no-op
    await asyncio.sleep(0.2)
    snap = m.snapshot()
    assert snap.running is False and snap.last_s is None and snap.window_max_s is None
    assert snap.samples > 0


def test_gauges_name_every_reading_under_the_prefix() -> None:
    snap = LagSnapshot(
        running=True,
        last_s=0.01,
        window_max_s=None,
        window_s=60,
        samples=9,
        stalls=2,
        stalled_s=3.5,
        on_stall_failures=0,
    )
    gs = snap.gauges("app_loop", {"proc": "api"})
    assert [(g.name, g.value, type(g)) for g in gs] == [
        ("app_loop_lag_sampler_up", 1.0, Gauge),
        ("app_loop_lag_seconds", 0.01, Gauge),
        ("app_loop_lag_max_seconds", None, Gauge),  # unknown renders NaN, never 0
        ("app_loop_stalls_total", 2.0, Total),
        ("app_loop_stalled_seconds_total", 3.5, Total),
    ]
    assert all(g.labels == {"proc": "api"} for g in gs)


@pytest.mark.parametrize(
    "kw",
    [{"interval_s": 0}, {"window_s": -1}, {"stall_s": float("nan")}, {"check_s": 0}, {"interval_s": 2, "window_s": 1}],
)
def test_bad_arguments_are_refused(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must"):
        LoopLagMonitor(**kw)


async def test_the_middleware_tracks_requests_and_passes_others_through() -> None:
    m = LoopLagMonitor()
    seen: list[tuple[str, tuple[str, ...]]] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen.append((scope["type"], m.in_flight()))

    mw = LagTrackingMiddleware(app, m)
    await mw({"type": "http", "method": "POST", "path": "/run/x"}, None, None)  # type: ignore[arg-type]
    await mw({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    labelled = LagTrackingMiddleware(app, m, label=lambda s: "custom")
    await labelled({"type": "websocket", "path": "/ws"}, None, None)  # type: ignore[arg-type]
    assert seen[0][0] == "http" and seen[0][1][0].startswith("POST /run/x (")
    assert seen[1] == ("lifespan", ())
    assert seen[2][1][0].startswith("custom (")
    assert m.in_flight() == ()  # released after the request


def test_no_loop_frames_before_the_sampler_runs_or_for_a_gone_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    m = LoopLagMonitor(interval_s=0.05, stall_s=0.2)
    assert m._loop_frames() is None  # no loop thread recorded yet
    m._loop_thread = -1  # a thread id no live thread has
    assert m._loop_frames() is None
    monkeypatch.delattr("sys._current_frames")  # an interpreter without the hook
    assert m._loop_frames() is None


class _OneLook:
    """A stop event that lets the watcher look exactly once."""

    def __init__(self) -> None:
        self.looks = 0

    def wait(self, timeout: float) -> bool:
        self.looks += 1
        return self.looks > 1


def test_a_capture_for_a_sleep_that_ended_meanwhile_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    m = LoopLagMonitor(interval_s=0.05, stall_s=0.2, clock=lambda: now[0])
    m._seq, m._due = 1, now[0] - 1.0  # sleep #1 is long overdue: the watcher captures

    def frames_while_the_sleep_ends() -> None:
        m._seq, m._due = 2, None  # the hold ended and the sampler moved on mid-capture

    monkeypatch.setattr(m, "_loop_frames", frames_while_the_sleep_ends)
    m._watch_loop(_OneLook())  # type: ignore[arg-type]
    assert m._capture is None


def test_an_overdue_sleep_is_captured_once(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    m = LoopLagMonitor(interval_s=0.05, stall_s=0.2, clock=lambda: now[0])
    m._seq, m._due = 1, now[0] - 1.0
    m._watch_loop(_OneLook())  # type: ignore[arg-type]
    assert m._capture is not None and m._capture[0] == 1
