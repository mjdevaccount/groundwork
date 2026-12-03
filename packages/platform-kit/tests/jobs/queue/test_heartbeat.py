"""The threaded heartbeat, its memory watch and the DB-API writer."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.jobs.queue import Hooks
from platform_kit.jobs.queue.heartbeat import DbapiWriter, Heartbeat, MemoryWatch, beat_statement, cgroup_mem

from .rig import Log

if TYPE_CHECKING:
    from pathlib import Path


def test_cgroup_mem_reads_current_and_limit_and_none_otherwise(tmp_path: Path) -> None:
    assert cgroup_mem(tmp_path) is None  # no files: not containerized
    (tmp_path / "memory.current").write_text("100\n")
    (tmp_path / "memory.max").write_text("400\n")
    assert cgroup_mem(tmp_path) == (100, 400)
    (tmp_path / "memory.max").write_text("max\n")
    assert cgroup_mem(tmp_path) is None  # uncapped
    (tmp_path / "memory.current").write_text("junk")
    assert cgroup_mem(tmp_path) is None
    assert cgroup_mem() is None or isinstance(cgroup_mem(), tuple)  # the default root reads too


def test_memory_watch_warns_on_the_rising_edge_and_rearms() -> None:
    readings: list[tuple[int, int] | None] = [None, (90, 100), (95, 100), (10, 100), (90, 100), (5, 0)]
    log = Log()
    watch = MemoryWatch(7, "k", log, sample=lambda: readings.pop(0))
    for _ in range(6):
        watch.tick()
    assert watch.peak == 95
    pressure = [kw for _, e, kw in log.lines if e == "job_memory_pressure"]
    assert len(pressure) == 2  # the second excursion after a recede is reported too
    assert pressure[0]["id"] == 7 and pressure[0]["kind"] == "k" and pressure[0]["pct"] == 90.0


def test_beat_statement_names_the_table_and_refuses_a_bad_name() -> None:
    assert "UPDATE app.jobs" in beat_statement("app.jobs") and "%(rss)s" in beat_statement("app.jobs")
    with pytest.raises(ValueError, match="job table"):
        beat_statement("jobs; drop")


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def execute(self, sql: str, params: dict[str, Any]) -> None:
        if self.conn.fail:
            raise OSError("gone")
        self.conn.calls.append(params)

    def close(self) -> None:
        self.conn.cursors_closed += 1


class _Conn:
    def __init__(self, *, fail: bool = False, close_raises: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.fail, self.close_raises = fail, close_raises
        self.cursors_closed = self.commits = 0

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def commit(self) -> None:
        self.commits += 1

    def close(self) -> None:
        self.closed = True
        if self.close_raises:
            raise OSError("already broken")


def test_dbapi_writer_connects_lazily_reconnects_and_closes_quietly() -> None:
    made: list[_Conn] = []

    def connect() -> _Conn:
        made.append(_Conn(close_raises=len(made) == 1))
        return made[-1]

    w = DbapiWriter(connect, "app.jobs")
    assert made == []
    w.beat(5, 123)
    w.beat(5, 124)
    assert len(made) == 1 and made[0].calls == [{"id": 5, "rss": 123}, {"id": 5, "rss": 124}]
    assert made[0].cursors_closed == 2 and made[0].commits == 2  # every beat commits
    made[0].closed = True  # the server dropped it
    w.beat(5, 1)
    assert len(made) == 2
    w.close()  # closing a broken connection raises; swallowed
    w.close()  # nothing held
    assert made[1].closed


def test_dbapi_writer_closes_the_cursor_when_execute_fails() -> None:
    conn = _Conn(fail=True)
    w = DbapiWriter(lambda: conn, "app.jobs")
    with pytest.raises(OSError, match="gone"):
        w.beat(1, 0)
    assert conn.cursors_closed == 1 and conn.commits == 0


class _ListWriter:
    def __init__(self, fail_first: int = 0, die: bool = False, block: threading.Event | None = None) -> None:
        self.beats: list[tuple[int, int]] = []
        self.closes = 0
        self._fail, self._die, self._block = fail_first, die, block

    def beat(self, job_id: int, peak_rss_bytes: int) -> None:
        if self._block is not None:
            self._block.wait(5)
        if self._die:
            raise KeyboardInterrupt  # a BaseException escapes the per-beat guard
        if self._fail:
            self._fail -= 1
            raise OSError("write failed")
        self.beats.append((job_id, peak_rss_bytes))

    def close(self) -> None:
        self.closes += 1


def _wait(cond: Any, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:  # pragma: no cover - only on a failing test
            raise AssertionError("condition not reached")
        time.sleep(0.005)


def test_heartbeat_beats_off_thread_with_the_peak_and_survives_failures() -> None:
    log = Log()
    writer = _ListWriter(fail_first=1)
    samples = iter([(50, 100), None])

    def sample() -> tuple[int, int] | None:
        got = next(samples, (60, 100))
        if got is None:
            raise RuntimeError("cgroup read failed")
        return got

    hb = Heartbeat(9, "k", writer=writer, hooks=Hooks(log=log), sample=sample, heartbeat_s=0.02, sample_s=0.01)
    assert hb.start() is hb
    _wait(lambda: len(writer.beats) >= 2)
    hb.stop()
    assert hb.write_failures == 1 and not hb.died and hb.beats == len(writer.beats)
    assert writer.beats[-1] == (9, 60) and hb.peak == 60
    assert writer.closes >= 2  # one after the failed write, one at stop
    assert {"heartbeat_tick_failed", "heartbeat_sample_failed"} <= set(log.events())


def test_a_dead_beater_says_so_and_a_stuck_one_is_reported_at_stop() -> None:
    log = Log()
    hb = Heartbeat(3, "k", writer=_ListWriter(die=True), hooks=Hooks(log=log), sample=lambda: None,
                   heartbeat_s=0.01, sample_s=0.01)  # fmt: skip
    hb.start()
    _wait(lambda: hb.died)
    hb.stop()
    assert "heartbeat_thread_died" in log.events()

    gate = threading.Event()
    stuck = Heartbeat(4, "k", writer=_ListWriter(block=gate), hooks=Hooks(log=log), sample=lambda: None,
                      heartbeat_s=0.01, sample_s=0.01, join_timeout_s=0.05)  # fmt: skip
    stuck.start()
    time.sleep(0.05)
    stuck.stop()
    gate.set()
    assert "heartbeat_thread_would_not_stop" in log.events()


def test_heartbeat_defaults_to_stdlib_logging() -> None:
    hb = Heartbeat(1, "k", writer=_ListWriter())
    assert hb.memory.kind == "k" and hb.beats == 0
