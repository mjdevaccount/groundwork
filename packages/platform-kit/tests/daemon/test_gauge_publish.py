"""daemon.gauge_publish: counters land as increments, quiet series are re-vouched, a failed write is
given back and reported once per streak, one bad series costs only itself."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.daemon.gauge_publish import GaugePublisher, PublishHooks
from platform_kit.daemon.gauges import Gauge, Total

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

TABLE = "tel.gauges"
EV = "svc_events_total"


class Db:
    """Records every statement each transaction ran; `fail` makes the next transactions raise."""

    def __init__(self) -> None:
        self.txns: list[list[tuple[str, dict[str, Any]]]] = []
        self.answers: list[list[dict[str, Any]]] = []
        self.fail: BaseException | None = None
        self.fail_on_commit = False
        self.fail_on_exit = False

    def run(self, sql: str, params: Any) -> list[dict[str, Any]]:
        if self.fail is not None:
            raise self.fail
        self.txns[-1].append((sql, dict(params)))
        return self.answers.pop(0) if self.answers and sql.lstrip().startswith("DELETE") else []

    @asynccontextmanager
    async def unit(self) -> AsyncIterator[Any]:
        db = self
        self.txns.append([])

        class Txn:
            async def execute(self, sql: str, params: Any, /) -> list[dict[str, Any]]:
                return db.run(sql, params)

            async def commit(self) -> None:
                if db.fail_on_commit:
                    raise OSError("commit lost")

        yield Txn()
        if self.fail_on_exit:
            raise OSError("close lost")

    @contextmanager
    def sync_unit(self) -> Iterator[Any]:
        self.txns.append([])
        yield self.run

    def values(self, i: int = -1) -> list[tuple[str, float | None]]:
        return [(p["name"], p["value"]) for _, p in self.txns[i] if "value" in p]


class Heard:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def hooks(self) -> PublishHooks:
        return PublishHooks(
            refused=lambda d, why, first: self.events.append(("refused", d, first)),
            failed=lambda d, exc, first: self.events.append(("failed", d, str(exc), first)),
            recovered=lambda d: self.events.append(("recovered", d)),
            retired=lambda row: self.events.append(("retired", row["name"])),
        )


def _pub(db: Db, heard: Heard | None = None, clock: list[float] | None = None) -> GaugePublisher:
    t = clock if clock is not None else [0.0]
    return GaugePublisher(TABLE, unit=db.unit, sync_unit=db.sync_unit, sync_timeout_s=2.0,
                          hooks=(heard or Heard()).hooks(), clock=lambda: t[0])  # fmt: skip


async def test_counters_land_as_increments_and_gauges_as_values() -> None:
    db = Db()
    pub = _pub(db)
    assert await pub.write("w", [Total(EV, 2.0), Gauge("svc_tick_ts", 9.0)])
    assert await pub.write("w", [Total(EV, 5.0)])
    assert db.values(0) == [(EV, 2.0), ("svc_tick_ts", 9.0)]
    assert db.values(1) == [(EV, 3.0)]


async def test_a_failed_write_gives_the_increment_back_and_is_reported_once_per_streak() -> None:
    db, heard = Db(), Heard()
    pub = _pub(db, heard)
    db.fail = OSError("db down")
    assert await pub.write("w", [Total(EV, 3.0)]) is False
    assert await pub.write("w", [Total(EV, 4.0)]) is False
    db.fail = None
    assert await pub.write("w", [Total(EV, 4.0)]) is True
    assert db.values() == [(EV, 4.0)], "nothing landed before, so all 4 are added now"
    assert heard.events == [("failed", "w", "db down", True), ("failed", "w", "db down", False), ("recovered", "w")]


async def test_a_lost_commit_is_given_back_too() -> None:
    db = Db()
    pub = _pub(db)
    db.fail_on_commit = True
    assert await pub.write("w", [Total(EV, 3.0)]) is False
    db.fail_on_commit = False
    assert await pub.write("w", [Total(EV, 3.0)])
    assert db.values() == [(EV, 3.0)]


async def test_a_write_that_fails_after_its_commit_keeps_the_landed_count() -> None:
    """The commit landed, the session's close did not: the count is IN the row, so giving it back
    would add it twice on the next write."""
    db = Db()
    pub = _pub(db)
    db.fail_on_exit = True
    assert await pub.write("w", [Total(EV, 3.0)]) is False
    db.fail_on_exit = False
    assert await pub.write("w", [Total(EV, 3.0)])
    assert db.values() == [(EV, 0.0)]


async def test_a_cancelled_write_gives_the_increment_back_and_propagates() -> None:
    db = Db()
    pub = _pub(db)
    db.fail = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await pub.write("w", [Total(EV, 3.0)])
    db.fail = None
    assert await pub.write("w", [Total(EV, 3.0)])
    assert db.values() == [(EV, 3.0)]


async def test_one_bad_series_is_left_out_said_once_and_nothing_renderable_writes_nothing() -> None:
    db, heard = Db(), Heard()
    pub = _pub(db, heard)
    assert await pub.write("w", [Gauge("svc_ok", 1.0), Gauge("svc bad", 1.0)])
    assert db.values() == [("svc_ok", 1.0)]
    assert await pub.write("bad-daemon", [Gauge("svc_ok", 1.0)]) is False
    assert await pub.write("bad-daemon", [Gauge("svc_ok", 1.0)]) is False
    assert len(db.txns) == 1, "nothing renderable: no transaction opened"
    assert heard.events == [("refused", "w", True), ("refused", "bad-daemon", True), ("refused", "bad-daemon", False)]


async def test_a_due_revouch_rewrites_every_quiet_series_of_this_daemon_once() -> None:
    db, clock = Db(), [0.0]
    pub = _pub(db, clock=clock)
    last, tick = Gauge("svc_last_ts", 1.0), Gauge("svc_tick_ts", 2.0)
    assert await pub.write("w", [last, tick, Total(EV, 4.0)])
    assert await pub.write("other", [Gauge("svc_beat_ts", 3.0)])
    clock[0] = pub.vouch_s - 1
    assert await pub.write("w", [tick])
    assert db.values() == [("svc_tick_ts", 2.0)], "not due yet"
    clock[0] = pub.vouch_s
    assert await pub.write("w", [tick])
    assert sorted(db.values()) == [(EV, 0.0), ("svc_last_ts", 1.0), ("svc_tick_ts", 2.0)], (
        "every remembered w series, never another daemon's; a re-vouched counter adds 0"
    )
    clock[0] = pub.vouch_s + 1
    assert await pub.write("w", [tick])
    assert db.values() == [("svc_tick_ts", 2.0)], "the clock restarts after a vouch"


async def test_a_retired_series_is_deleted_forgotten_and_heard_but_one_also_written_is_kept() -> None:
    db, heard = Db(), Heard()
    pub = _pub(db, heard)
    old = Total("svc_old_total", 5.0, {"r": "a"})
    assert await pub.write("w", [old, Gauge("svc_keep", 1.0)])
    db.answers = [[{"name": old.name}]]
    assert await pub.write("w", [Gauge("svc_keep", 1.0)], retire=[old, Gauge("svc_keep", None)])
    deletes = [p for sql, p in db.txns[-1] if sql.lstrip().startswith("DELETE")]
    assert deletes == [{"daemon": "w", "name": old.name, "labels": '{"r": "a"}'}], "svc_keep is written, not retired"
    assert ("retired", old.name) in heard.events
    assert await pub.write("w", [old])
    assert db.values() == [(old.name, 5.0)], "a retired counter starts over: all 5 again"


def test_the_sync_write_sets_local_timeouts_first_and_raises_after_the_rest_landed() -> None:
    db = Db()
    pub = _pub(db)
    assert pub.write_sync("w", [Total(EV, 2.0)]) == 1
    (first_sql, first_p), *_ = db.txns[-1]
    assert "set_config('statement_timeout', %(ms)s, true)" in first_sql and first_p == {"ms": "2000"}
    with pytest.raises(ValueError, match="refused, 1 written"):
        pub.write_sync("w", [Total(EV, 5.0), Gauge("svc bad", 1.0)])
    assert db.values() == [(EV, 3.0)]
    n = len(db.txns)
    with pytest.raises(ValueError, match="none written"):
        pub.write_sync("bad-daemon", [Gauge("svc_ok", 1.0)])
    assert len(db.txns) == n, "nothing renderable: no connection opened"


def test_no_sync_timeout_runs_no_set_config() -> None:
    db = Db()
    pub = GaugePublisher(TABLE, sync_unit=db.sync_unit)
    assert pub.write_sync("w", [Gauge("svc_x", 1.0)]) == 1
    assert not any("set_config" in sql for sql, _ in db.txns[-1])
    pub.note_failure("w", OSError("x"))  # the default hooks hear it and say nothing


def test_a_failed_sync_write_raises_and_gives_the_increment_back() -> None:
    db = Db()
    pub = _pub(db)
    db.fail = OSError("db down")
    with pytest.raises(OSError, match="db down"):
        pub.write_sync("w", [Total(EV, 3.0)])
    db.fail = None
    pub.write_sync("w", [Total(EV, 3.0)])
    assert db.values() == [(EV, 3.0)]


async def test_a_publisher_without_the_unit_a_write_needs_says_so_and_the_table_is_validated() -> None:
    heard = Heard()
    pub = GaugePublisher(TABLE, hooks=heard.hooks())
    assert await pub.write("w", [Gauge("svc_x", 1.0)]) is False, "write never raises, even misconfigured"
    assert heard.events[0][:2] == ("failed", "w") and "unit=" in heard.events[0][2]
    with pytest.raises(RuntimeError, match="sync_unit="):
        pub.write_sync("w", [Gauge("svc_x", 1.0)])
    with pytest.raises(ValueError, match="gauge table"):
        GaugePublisher("gauges")


async def test_reset_forgets_everything() -> None:
    db = Db()
    pub = _pub(db)
    assert await pub.write("w", [Total(EV, 2.0)])
    pub.note_failure("w", OSError("x"))
    pub.reset()
    assert not pub.vouched and not pub.last_vouch
    assert await pub.write("w", [Total(EV, 2.0)])
    assert db.values() == [(EV, 2.0)], "a fresh process: the whole running total is new"
