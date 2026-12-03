"""daemon.gauge_store against a REAL Postgres, through BOTH drivers: an async SQLAlchemy session
(`gauge_session`, `:named` binds) and a synchronous DB-API connection (psycopg2, `pyformat`).

The unit tests prove what each store hands its executor; only Postgres proves what the statements
DO: a counter row is ADDED to (a NULL on either side keeps the other), a gauge row is SET, labels in
any key order are ONE series, the prune and the retirement delete what they say and return it."""

from __future__ import annotations

import datetime as dt
import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from platform_kit.daemon.gauge_publish import GaugePublisher
from platform_kit.daemon.gauge_session import session_store, session_unit
from platform_kit.daemon.gauge_store import GaugeStore, ddl
from platform_kit.daemon.gauges import Gauge, Total

from ..pg import dsn, scratch_schema

if TYPE_CHECKING:
    from collections.abc import Iterator

T0 = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.UTC)
EV = "svc_events_total"


async def _table(maker: Any, schema: str) -> str:
    table = f"{schema}.gauges"
    async with maker() as s:
        await s.execute(text(ddl(table)))
        await s.commit()
    return table


async def _rows(maker: Any, table: str) -> dict[tuple[str, str, str], float | None]:
    async with maker() as s:
        rows = await session_store(s, table).read_all()
    return {(r["daemon"], r["name"], json.dumps(r["labels"], sort_keys=True)): r["value"] for r in rows}


async def test_counters_add_gauges_set_and_a_null_keeps_the_other_side() -> None:
    async with scratch_schema() as (maker, schema):
        table = await _table(maker, schema)
        async with maker() as s:
            store = session_store(s, table)
            await store.upsert("w", [Total(EV, 3.0, {"b": "2", "a": "1"}), Gauge("svc_g", 1.0)], T0)
            await store.upsert("w", [Total(EV, 2.0, {"a": "1", "b": "2"}), Gauge("svc_g", 7.0)], T0)
            await store.upsert("w", [Total("svc_n_total", None), Total(EV, None, {"a": "1", "b": "2"})], T0)
            await store.upsert("w", [Total("svc_n_total", 4.0)], T0)
            await s.commit()
        got = await _rows(maker, table)
        assert got[("w", EV, '{"a": "1", "b": "2"}')] == 5.0, "added, one series in any key order; +NULL keeps 5"
        assert got[("w", "svc_g", "{}")] == 7.0, "a gauge is set"
        assert got[("w", "svc_n_total", "{}")] == 4.0, "stored NULL + 4 = 4, never coerced to 0"


async def test_retire_and_both_prunes_delete_and_return_what_they_say() -> None:
    async with scratch_schema() as (maker, schema):
        table = await _table(maker, schema)
        async with maker() as s:
            store = session_store(s, table)
            await store.upsert("w", [Gauge("svc_old", 1.0)], T0 - dt.timedelta(hours=2))
            await store.upsert("w", [Gauge("svc_new", 1.0), Gauge("svc_moved", 1.0, {"r": "a"})], T0)
            await s.execute(  # a row from before the write refused this shape (or from SQL past the store)
                text(f"INSERT INTO {table} (daemon, name, labels, value) VALUES ('bad-daemon', 'svc_x', '{{}}', 1)")
            )
            gone = await store.retire("w", [Gauge("svc_moved", None, {"r": "a"}), Gauge("svc_absent", None)])
            assert [(r["name"], r["labels"]) for r in gone] == [("svc_moved", {"r": "a"})]
            old = await store.prune_older_than(3600.0, now=T0)
            assert [r["name"] for r in old] == ["svc_old"]
            bad = await store.prune_unrenderable()
            assert [r["daemon"] for r in bad] == ["bad-daemon"]
            await s.commit()
        assert set(await _rows(maker, table)) == {("w", "svc_new", "{}")}


async def test_the_sync_store_on_a_dbapi_connection_runs_the_same_statements_in_one_transaction() -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    async with scratch_schema() as (maker, schema):
        table = await _table(maker, schema)
        url = dsn().replace("postgresql+asyncpg://", "postgresql://", 1)

        @contextmanager
        def unit() -> Iterator[Any]:
            conn = psycopg2.connect(url, connect_timeout=10)  # NOT autocommit: SET LOCAL needs a transaction
            try:
                with conn, conn.cursor() as cur:  # `with conn` commits on a clean exit

                    def execute(sql: str, params: Any, /) -> list[dict[str, Any]]:
                        cur.execute(sql, dict(params))
                        if cur.description is None:
                            return []
                        cols = [c[0] for c in cur.description]
                        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]

                    yield execute
            finally:
                conn.close()

        pub = GaugePublisher(table, sync_unit=unit, sync_timeout_s=2.0)
        assert pub.write_sync("streamer", [Total(EV, 2.0), Gauge("svc_beat_ts", 1.0)]) == 2
        assert pub.write_sync("streamer", [Total(EV, 5.0)]) == 1
        with unit() as execute:
            store = GaugeStore(execute, table)
            store.set_local_timeouts(2.0)
            timeouts = execute("SELECT current_setting('lock_timeout') AS lt", {})
            assert timeouts == [{"lt": "2s"}], "SET LOCAL holds inside the caller's transaction"
            assert {r["name"] for r in store.read_all()} == {EV, "svc_beat_ts"}
        with unit() as execute:
            assert execute("SELECT current_setting('lock_timeout') AS lt", {}) == [{"lt": "0"}], "and ends with it"
        assert (await _rows(maker, table))[("streamer", EV, "{}")] == 5.0, "2, then the increment 3"


async def test_the_async_publisher_lands_through_a_session_unit() -> None:
    async with scratch_schema() as (maker, schema):
        table = await _table(maker, schema)
        pub = GaugePublisher(table, unit=session_unit(maker))
        assert await pub.write("w", [Total(EV, 2.0), Gauge("svc_tick_ts", 9.0)])
        assert await pub.write("w", [Total(EV, 6.0)], retire=[Gauge("svc_tick_ts", None)])
        assert await _rows(maker, table) == {("w", EV, "{}"): 6.0}
