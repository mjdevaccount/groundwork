"""platform_kit.queue.pgmq: the cast contract on a recording session, then every statement against a
REAL Postgres with pgmq installed (a faked session proves the caller, never the statement)."""

from __future__ import annotations

import datetime as dt
import uuid
from contextlib import asynccontextmanager
from importlib.resources import files
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from platform_kit.queue.pgmq import DEAD_LETTER_WINDOW, PgmqQueue, QueueMetrics, dead_letter_ddl, queue_metrics

from ..pg import scratch_schema

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class _Result:
    def __init__(self, scalar: Any = 1) -> None:
        self._scalar = scalar

    def scalar(self) -> Any:
        return self._scalar

    def __iter__(self) -> Any:
        return iter(())


class _Session:
    """Records every statement; answers `scalar` with the value it was built with."""

    def __init__(self, scalar: Any = 1) -> None:
        self.sql: list[str] = []
        self._value = scalar

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        self.sql.append(str(stmt))
        return _Result(self._value)


async def test_every_overloaded_bind_is_cast() -> None:
    s = _Session()
    q = PgmqQueue(s)
    assert await q.send("jobs_a", {"k": "x"}) == 1
    assert await q.send_delayed("jobs_a", {}, 30) == 1
    assert await q.read("jobs_a", vt=10, qty=2) == []
    await q.delete("jobs_a", 1)
    await q.archive("jobs_a", 2)
    await q.set_vt("jobs_a", 3, 60)
    assert await q.depth("jobs_a") == 1
    joined = " | ".join(s.sql)
    # set_vt and the delayed send are the overloaded ones: an uncast int bind is AmbiguousFunctionError.
    assert "pgmq.set_vt(CAST(:q AS text), CAST(:i AS bigint), CAST(:vt AS integer))" in joined
    assert "pgmq.send(CAST(:q AS text), CAST(:m AS jsonb), CAST(:d AS integer))" in joined
    assert all("CAST(:q AS text)" in stmt for stmt in s.sql)


async def test_a_depth_nobody_read_is_not_an_empty_queue() -> None:
    with pytest.raises(LookupError, match="jobs_a"):
        await PgmqQueue(_Session(scalar=None)).depth("jobs_a")


async def test_the_counter_function_name_is_validated() -> None:
    with pytest.raises(ValueError, match="dead-letter function"):
        await queue_metrics(_Session(), dead_letter_fn="dead; DROP TABLE x")
    with pytest.raises(ValueError, match="dead-letter function"):
        dead_letter_ddl("Counts")
    (plain,) = dead_letter_ddl("app.dead", default_window=dt.timedelta(hours=1))
    assert "SECURITY DEFINER" not in plain and "DEFAULT interval '3600 seconds'" in plain
    create, revoke = dead_letter_ddl("app.dead", security_definer=True)
    assert "SET search_path = pg_catalog, pg_temp" in create and "DEFAULT interval '172800 seconds'" in create
    assert revoke == "REVOKE EXECUTE ON FUNCTION app.dead(interval) FROM PUBLIC"
    assert dt.timedelta(hours=48) == DEAD_LETTER_WINDOW


# -- real Postgres -----------------------------------------------------------------------------------


async def _ensure_pgmq(maker: Any) -> None:
    """Install pgmq SQL-only (the script the `pgmq` client ships) once per database. Through the raw
    driver connection: the script is many statements, which only the simple-query path runs."""
    async with maker() as s:
        driver = (await (await s.connection()).get_raw_connection()).driver_connection
        if await driver.fetchval("SELECT to_regnamespace('pgmq') IS NULL"):
            await driver.execute(files("pgmq").joinpath("sql", "pgmq.sql").read_text(encoding="utf-8"))
        await s.commit()


@asynccontextmanager
async def _queues(n: int) -> AsyncIterator[tuple[Any, str, list[str]]]:
    """(session maker, scratch schema, n fresh queue names), every queue dropped on the way out."""
    async with scratch_schema() as (maker, schema):
        await _ensure_pgmq(maker)
        names = [f"t_{uuid.uuid4().hex[:12]}" for _ in range(n)]
        async with maker() as s:
            for name in names:
                await s.execute(text("SELECT pgmq.create(CAST(:q AS text))"), {"q": name})
            await s.commit()
        try:
            yield maker, schema, names
        finally:
            async with maker() as s:
                for name in names:
                    await s.execute(text("SELECT pgmq.drop_queue(CAST(:q AS text))"), {"q": name})
                await s.commit()


async def test_a_message_round_trips_and_redelivers_after_its_visibility_timeout() -> None:
    async with _queues(1) as (maker, _, (name,)), maker() as s:
        q = PgmqQueue(s)
        first = await q.send(name, {"n": 1})
        await q.send_delayed(name, {"n": 2}, 3600)
        await s.commit()
        assert await q.depth(name) == 2
        got = await q.read(name, vt=0, qty=5)  # the delayed one stays invisible
        assert [(m["msg_id"], m["read_ct"], m["message"]) for m in got] == [(first, 1, {"n": 1})]
        again = await q.read(name, vt=60)  # vt=0 above: visible again, a second delivery
        assert again[0]["read_ct"] == 2 and await q.read(name) == []
        await q.set_vt(name, first, 0)
        assert (await q.read(name, vt=60))[0]["read_ct"] == 3
        await q.delete(name, first)
        await s.commit()
        assert await q.depth(name) == 1


async def test_a_send_in_a_rolled_back_transaction_never_lands() -> None:
    """The outbox guarantee: the session is the caller's and nothing here commits."""
    async with _queues(1) as (maker, _, (name,)):
        async with maker() as s:
            await PgmqQueue(s).send(name, {"n": 1})
            await s.rollback()
        async with maker() as s:
            assert await PgmqQueue(s).depth(name) == 0


async def test_every_queue_reports_without_wiring_and_dead_letters_count_inside_the_window() -> None:
    async with _queues(2) as (maker, schema, (busy, idle)):
        async with maker() as s:
            for stmt in dead_letter_ddl(f"{schema}.dead", security_definer=True):
                await s.execute(text(stmt))
            q = PgmqQueue(s)
            gone = await q.send(busy, {"n": 1})
            await q.send(busy, {"n": 2})
            await q.archive(busy, gone)
            await s.commit()

            plain = {m.queue_name: m for m in await queue_metrics(s)}
            counted = {m.queue_name: m for m in await queue_metrics(s, dead_letter_fn=f"{schema}.dead")}
            no_arg = (await s.execute(text(f"SELECT count(*) FROM {schema}.dead()"))).scalar()
            public = (
                await s.execute(text(f"SELECT has_function_privilege('public', '{schema}.dead(interval)', 'EXECUTE')"))
            ).scalar()
            ancient = await queue_metrics(
                s, dead_letter_fn=f"{schema}.dead", dead_letter_window=dt.timedelta(microseconds=0)
            )
        assert plain[busy] == QueueMetrics(
            queue_name=busy,
            depth=1,
            total=2,
            oldest_age_s=plain[busy].oldest_age_s,
            newest_age_s=plain[busy].newest_age_s,
            dead_letter=None,
        )
        assert plain[busy].oldest_age_s is not None and plain[idle].oldest_age_s is None
        assert plain[idle].depth == 0 and plain[idle].dead_letter is None
        assert counted[busy].dead_letter == 1 and counted[idle].dead_letter == 0
        assert no_arg is not None and no_arg >= 2 and public is False  # the default answers; PUBLIC revoked
        assert {m.queue_name: m.dead_letter for m in ancient if m.queue_name in (busy, idle)} == {busy: 0, idle: 0}
        names = [m.queue_name for m in await _all(maker)]
        assert names == sorted(names)


async def test_a_queue_whose_archive_table_is_gone_counts_zero() -> None:
    """The counter's `undefined_table` arm: a listed queue with no archive table is 0, not an error."""
    async with _queues(1) as (maker, schema, (name,)):
        async with maker() as s:
            for stmt in dead_letter_ddl(f"{schema}.dead"):
                await s.execute(text(stmt))
            await s.execute(text(f"DROP TABLE pgmq.a_{name}"))
            got = {m.queue_name: m.dead_letter for m in await queue_metrics(s, dead_letter_fn=f"{schema}.dead")}
            await s.rollback()
        assert got[name] == 0


async def _all(maker: Any) -> list[QueueMetrics]:
    async with maker() as s:
        return await queue_metrics(s)
