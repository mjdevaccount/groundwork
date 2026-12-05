"""HeartbeatFile: the liveness file a healthcheck reads, its hook, its staleness check."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

import pytest

from platform_kit.daemon import heartbeat
from platform_kit.daemon.heartbeat import HeartbeatFile, age_s, main

if TYPE_CHECKING:
    import pathlib


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_beat_writes_the_wall_time_and_throttles(tmp_path: pathlib.Path) -> None:
    clock, p = _Clock(), tmp_path / "hb"
    hb = HeartbeatFile(p, clock=clock, wall=lambda: 1_700_000_000.7)
    assert hb.path == p
    assert hb.beat() is True
    assert p.read_text(encoding="ascii") == "1700000000"
    p.unlink()
    clock.t += 4.9
    assert hb.beat() is False  # inside the 5 s window: no write
    assert not p.exists()
    clock.t += 0.1
    assert hb.beat() is True and p.exists()
    assert hb.beat(min_interval_s=0.0) is True  # a per-call interval overrides the instance's
    assert hb.beats == 3 and hb.write_failures == 0


def test_the_first_beat_always_writes_whatever_the_clock_reads(tmp_path: pathlib.Path) -> None:
    """A monotonic clock near zero (a fresh boot) must not throttle the very first beat."""
    hb = HeartbeatFile(tmp_path / "hb", clock=lambda: 0.0)
    assert hb.beat() is True


def test_the_hook_runs_on_every_unthrottled_beat_only(tmp_path: pathlib.Path) -> None:
    calls: list[int] = []
    clock = _Clock()
    hb = HeartbeatFile(tmp_path / "hb", clock=clock, on_beat=lambda: calls.append(1))
    hb.beat()
    hb.beat()  # throttled: no hook either
    clock.t += 10
    hb.beat()
    assert calls == [1, 1]


def test_a_failing_write_never_raises_is_counted_and_logged_once(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    calls: list[int] = []
    hb = HeartbeatFile(blocker / "nope" / "hb", min_interval_s=0.0, on_beat=lambda: calls.append(1))
    with caplog.at_level(logging.WARNING, logger="platform_kit.daemon.heartbeat"):
        assert hb.beat() is False
        assert hb.beat() is False
    assert hb.write_failures == 2 and hb.beats == 0
    assert [r.getMessage().split()[0] for r in caplog.records] == ["heartbeat_write_failed"]
    assert calls == [1, 1]  # the hook (the scraped twin) still runs when the file cannot be written


def test_a_failing_hook_never_costs_the_beat(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    def boom() -> None:
        raise RuntimeError("gauge store down")

    hb = HeartbeatFile(tmp_path / "hb", min_interval_s=0.0, on_beat=boom)
    with caplog.at_level(logging.WARNING, logger="platform_kit.daemon.heartbeat"):
        assert hb.beat() is True
        assert hb.beat() is True
    assert hb.hook_failures == 2
    assert [r.getMessage().split()[0] for r in caplog.records] == ["heartbeat_hook_failed"]


def test_a_negative_interval_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="min_interval_s"):
        HeartbeatFile(tmp_path / "hb", min_interval_s=-1)


def test_the_task_ticks_and_is_held_until_it_ends(tmp_path: pathlib.Path) -> None:
    p = tmp_path / "hb"
    hb = HeartbeatFile(p)

    async def run() -> None:
        task = hb.start_task(interval_s=0.01)
        assert task in hb._tasks  # held: the loop keeps only a weak reference
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task not in hb._tasks

    asyncio.run(run())
    assert hb.beats >= 2 and p.exists()


def test_the_ticker_writes_off_the_loop_and_runs_the_hook_on_it(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 2026-12-05 stall: open(path, "w") held by the filesystem for seconds, inline on the loop.
    A write held 0.3 s must not hold the loop; the hook stays on the loop thread."""
    import pathlib as _pathlib

    real = _pathlib.Path.write_text
    writer_threads: list[int] = []

    def held_write(self: _pathlib.Path, *a: object, **kw: object) -> int:
        writer_threads.append(threading.get_ident())
        time.sleep(0.3)
        return real(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(_pathlib.Path, "write_text", held_write)
    hook_threads: list[int] = []
    hb = HeartbeatFile(tmp_path / "hb", on_beat=lambda: hook_threads.append(threading.get_ident()))

    async def run() -> tuple[int, float]:
        loop_thread = threading.get_ident()
        task = hb.start_task(interval_s=0.01)
        worst, last = 0.0, time.perf_counter()
        while time.perf_counter() - last < 1.0 and hb.beats < 2:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            worst, last = max(worst, now - last), now
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return loop_thread, worst

    loop_thread, worst = asyncio.run(run())
    assert hb.beats >= 2
    assert worst < 0.15, f"the loop was held {worst:.3f}s by a heartbeat write"
    assert writer_threads and loop_thread not in writer_threads
    assert hook_threads and set(hook_threads) == {loop_thread}


def test_abeat_throttles_like_beat(tmp_path: pathlib.Path) -> None:
    clock, p = _Clock(), tmp_path / "hb"
    hb = HeartbeatFile(p, clock=clock)

    async def run() -> list[bool]:
        first = await hb.abeat()
        second = await hb.abeat()  # inside the 5 s window
        clock.t += 5
        return [first, second, await hb.abeat()]

    assert asyncio.run(run()) == [True, False, True]
    assert hb.beats == 2 and p.exists()


def test_a_slow_write_is_counted_and_logged(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Off the loop, a disk stall no longer shows as loop lag: the heartbeat itself names it."""
    reads = iter([0.0, 0.001, 10.0, 12.5])
    hb = HeartbeatFile(tmp_path / "hb", min_interval_s=0.0, timer=lambda: next(reads))
    with caplog.at_level(logging.WARNING, logger="platform_kit.daemon.heartbeat"):
        hb.beat()
        assert hb.slow_writes == 0 and hb.last_write_s == pytest.approx(0.001)
        hb.beat()
    assert hb.slow_writes == 1 and hb.last_write_s == pytest.approx(2.5)
    assert [r.getMessage() for r in caplog.records] == [f"heartbeat_write_slow path={hb.path} write_s=2.500"]


def test_a_failing_write_is_timed_too(tmp_path: pathlib.Path) -> None:
    reads = iter([0.0, 3.0])
    hb = HeartbeatFile(tmp_path / "missing" / "hb", timer=lambda: next(reads))
    assert hb.beat() is False
    assert hb.write_failures == 1 and hb.slow_writes == 1 and hb.last_write_s == pytest.approx(3.0)


def test_a_negative_slow_write_threshold_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="slow_write_s"):
        HeartbeatFile(tmp_path / "hb", slow_write_s=-0.1)


def test_the_task_refuses_a_loop_that_is_not_running(tmp_path: pathlib.Path) -> None:
    """Scheduled on a loop that never runs, the ticker would be a heartbeat that never beats."""
    hb = HeartbeatFile(tmp_path / "hb")
    with pytest.raises(RuntimeError):
        hb.start_task()


# -- the staleness check ----------------------------------------------------------------------------
def test_age_reads_the_mtime_and_none_when_absent(tmp_path: pathlib.Path) -> None:
    p = tmp_path / "hb"
    assert age_s(p) is None
    p.write_text("0", encoding="ascii")
    os.utime(p, (5000.0, 5000.0))
    assert age_s(p, now=5030.0) == pytest.approx(30.0)
    assert (age_s(p) or 0) > 30  # `now` defaults to the wall clock


def test_main_exit_codes(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = tmp_path / "hb"
    assert main([str(p), "60"]) == 2  # absent: unknown, not fresh
    HeartbeatFile(p).beat()
    assert main([str(p), "60"]) == 0
    os.utime(p, (1.0, 1.0))
    assert main([str(p), "60"]) == 1
    assert main([str(p)]) == 2
    assert main([str(p), "soon"]) == 2
    err = capsys.readouterr().err
    assert "absent" in err and "stale" in err and "usage" in err and "positive finite" in err


@pytest.mark.parametrize("limit", ["nan", "inf", "0", "-5"])
def test_main_refuses_a_limit_that_could_never_read_stale(tmp_path: pathlib.Path, limit: str) -> None:
    """MUST-FIRE: `age >= nan` is always False, so a mis-templated nan limit would read fresh forever."""
    p = tmp_path / "hb"
    p.write_text("0", encoding="ascii")
    os.utime(p, (1.0, 1.0))
    assert main([str(p), limit]) == 2


def test_main_reads_argv_when_none_is_passed(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(sys, "argv", ["heartbeat", str(tmp_path / "absent"), "1"])
    assert heartbeat.main() == 2


def test_the_module_runs_as_a_healthcheck(tmp_path: pathlib.Path) -> None:
    p = tmp_path / "hb"
    HeartbeatFile(p).beat()
    run = subprocess.run(
        [sys.executable, "-m", "platform_kit.daemon.heartbeat", str(p), "60"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
