"""daemon.gauge_publish, the process-side residue: `publish` (write from any thread, never raise),
`read_render` (an unreadable table is ONE counted error, never "nothing to report") and `prune`
(the janitor; "could not run" is None, never 0)."""

from __future__ import annotations

import asyncio
import datetime as dt
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.daemon.gauge_publish import GaugePublisher, PruneResult, PublishHooks
from platform_kit.daemon.gauges import AgeSeries, Gauge

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

TABLE = "tel.gauges"
NOW = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
ROW = {"daemon": "w", "name": "svc_tick_ts", "labels": {}, "value": 7.0, "observed_at": NOW}


class Db:
    """`rows` answers a SELECT; each DELETE pops the next of `deleted`; `fail` raises on any statement;
    `hang` makes every statement wait forever (a read that never finishes)."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.deleted: list[list[dict[str, Any]]] = []
        self.fail: Exception | None = None
        self.hang = False
        self.sql: list[str] = []
        self.commits = 0

    async def arun(self, sql: str, params: Any) -> list[dict[str, Any]]:
        if self.hang:
            await asyncio.Event().wait()
        return self.run(sql, params)

    def run(self, sql: str, _params: Any) -> list[dict[str, Any]]:
        if self.fail is not None:
            raise self.fail
        head = sql.split(maxsplit=1)[0]
        self.sql.append(head)
        if head == "SELECT":
            return self.rows
        if head == "DELETE":
            return self.deleted.pop(0) if self.deleted else []
        return []

    @asynccontextmanager
    async def unit(self) -> AsyncIterator[Any]:
        db = self

        class Txn:
            async def execute(self, sql: str, params: Any, /) -> list[dict[str, Any]]:
                return await db.arun(sql, params)

            async def commit(self) -> None:
                db.commits += 1

        yield Txn()

    @contextmanager
    def sync_unit(self) -> Iterator[Any]:
        yield self.run


class Heard:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def hooks(self) -> PublishHooks:
        return PublishHooks(
            failed=lambda d, exc, first: self.events.append(("failed", d, first)),
            recovered=lambda d: self.events.append(("recovered", d)),
            unreadable=lambda exc: self.events.append(("unreadable", type(exc).__name__)),
            prune_failed=lambda exc: self.events.append(("prune_failed", str(exc))),
        )


def _pub(db: Db, heard: Heard, *, unit: bool = True) -> GaugePublisher:
    return GaugePublisher(TABLE, unit=db.unit if unit else None, sync_unit=db.sync_unit, hooks=heard.hooks())


# -- publish ---------------------------------------------------------------------------------------
def test_publish_without_a_loop_writes_on_this_thread_and_a_raise_is_heard_not_thrown() -> None:
    db, heard = Db(), Heard()
    pub = _pub(db, heard)
    pub.publish("w", [Gauge("svc_tick_ts", 1.0)])
    assert "INSERT" in db.sql and heard.events == []
    db.fail = OSError("pool gone")
    pub.publish("w", [Gauge("svc_tick_ts", 2.0)])  # must not raise
    pub.publish("w", [Gauge("svc_tick_ts", 3.0)])
    assert heard.events == [("failed", "w", True), ("failed", "w", False)]
    db.fail = None
    pub.publish("w", [Gauge("svc_tick_ts", 4.0)])
    assert heard.events[-1] == ("recovered", "w")


async def test_publish_inside_a_loop_schedules_the_async_write_and_holds_the_task() -> None:
    db, heard = Db(), Heard()
    pub = _pub(db, heard)
    pub.publish("w", [Gauge("svc_tick_ts", 1.0)])
    assert len(pub.pending) == 1 and db.commits == 0
    await asyncio.gather(*pub.pending)
    assert db.commits == 1 and not pub.pending


# -- read_render -----------------------------------------------------------------------------------
async def test_read_render_renders_every_row_plus_the_live_ones() -> None:
    db, heard = Db([ROW]), Heard()
    lines, errors = await _pub(db, heard).read_render(now=NOW, age=AgeSeries("svc_age_s", "age"))
    assert errors == 0 and any(ln.startswith('svc_tick_ts{daemon="w"} 7') for ln in lines)
    assert any(ln.startswith('svc_age_s{daemon="w"} 0') for ln in lines) and heard.events == []


@pytest.mark.parametrize("how", ["raise", "hang", "no-unit"])
async def test_must_fire_an_unreadable_table_is_one_error_and_the_live_rows_still_render(how: str) -> None:
    db, heard = Db([ROW]), Heard()
    db.fail = OSError("down") if how == "raise" else None
    db.hang = how == "hang"
    live = [{**ROW, "daemon": "api", "name": "svc_lag_s"}]
    lines, errors = await _pub(db, heard, unit=how != "no-unit").read_render(now=NOW, live=live, timeout_s=0.05)
    assert errors == 1
    assert not any(ln.startswith("svc_tick_ts") for ln in lines)
    assert any(ln.startswith('svc_lag_s{daemon="api"}') for ln in lines)
    assert heard.events == [
        ("unreadable", {"raise": "OSError", "hang": "TimeoutError", "no-unit": "RuntimeError"}[how])
    ]


# -- prune -----------------------------------------------------------------------------------------
async def test_prune_deletes_the_unvouched_and_the_unrenderable_in_one_transaction() -> None:
    bad = {**ROW, "name": "bad name"}
    db, heard = Db([ROW, bad]), Heard()
    db.deleted = [[ROW], [bad]]
    got = await _pub(db, heard).prune(60.0, now=NOW)
    assert got == PruneResult(aged=[ROW], unrenderable=[bad])
    assert got is not None and got.count == 2 and db.commits == 1


@pytest.mark.parametrize("unit", [True, False])
async def test_must_fire_a_prune_that_could_not_run_is_none_never_zero(unit: bool) -> None:
    db, heard = Db(), Heard()
    db.fail = OSError("locked")
    assert await _pub(db, heard, unit=unit).prune(60.0) is None
    assert heard.events and heard.events[0][0] == "prune_failed" and db.commits == 0


@pytest.mark.parametrize("bad", [0.0, -1.0])
async def test_a_non_positive_window_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        await _pub(Db(), Heard()).prune(bad)
