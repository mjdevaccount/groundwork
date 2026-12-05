"""sqlkit.probe against a REAL Postgres: the ceiling makes a blocked probe fail FAST, and the ages are
the newest row inside the window (None outside it)."""

from __future__ import annotations

import asyncio
import datetime as dt
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from platform_kit.sqlkit import is_contention
from platform_kit.sqlkit.probe import SinkCheck, arm_lock_ceiling, latest_row_ages

from ..pg import scratch_schema

NOW = dt.datetime(2026, 8, 18, 15, 0, tzinfo=dt.UTC)


def test_must_fire_a_probe_behind_a_held_lock_fails_fast() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            t = f"{schema}.locked_t"
            async with maker() as setup:
                await setup.execute(text(f"CREATE TABLE {t} (ts timestamptz)"))
                await setup.commit()
            async with maker() as holder, maker() as probe:
                await holder.execute(text(f"LOCK TABLE {t} IN ACCESS EXCLUSIVE MODE"))
                await arm_lock_ceiling(probe, ms=100)
                started = time.monotonic()
                sink = SinkCheck("k", schema, "locked_t", "ts")
                with pytest.raises(DBAPIError) as err:
                    await latest_row_ages(probe, [sink], lookback=dt.timedelta(hours=1))
                assert time.monotonic() - started < 5, "the ceiling did not bound the wait"
                assert is_contention(err.value)
                await holder.rollback()

    asyncio.run(main())


def test_ages_are_the_newest_row_inside_the_window() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            async with maker() as s:
                for name in ("fresh_t", "old_t", "empty_t"):
                    await s.execute(text(f"CREATE TABLE {schema}.{name} (ts timestamptz)"))
                await s.execute(
                    text(f"INSERT INTO {schema}.fresh_t VALUES (:a), (:b), (:future)"),
                    {
                        "a": NOW - dt.timedelta(minutes=10),
                        "b": NOW - dt.timedelta(minutes=3),
                        "future": NOW + dt.timedelta(hours=1),
                    },
                )
                await s.execute(text(f"INSERT INTO {schema}.old_t VALUES (:a)"), {"a": NOW - dt.timedelta(days=9)})
                await s.commit()
                checks = [SinkCheck(k, schema, f"{k}_t", "ts") for k in ("fresh", "old", "empty")]
                got = await latest_row_ages(s, checks, lookback=dt.timedelta(hours=96), now=NOW)
            assert got["fresh"]["age_s"] == 180, "the future row or the older row was read"
            assert got["fresh"]["latest"] == NOW - dt.timedelta(minutes=3)
            assert got["old"] == {"age_s": None, "latest": None}
            assert got["empty"] == {"age_s": None, "latest": None}

    asyncio.run(main())
