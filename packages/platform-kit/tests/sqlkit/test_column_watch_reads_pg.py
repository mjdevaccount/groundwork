"""The column watch against a REAL Postgres: every statement executes, and a whole run over a table
the test creates reaches the verdict the fakes promise. A faked session proves the caller, never
the statement."""

from __future__ import annotations

import asyncio
import datetime as dt

from sqlalchemy import text

from platform_kit.sqlkit.column_watch import Closure, ColumnWatch, Window, run
from platform_kit.sqlkit.column_watch.reads import Reads
from platform_kit.watch.spec import Status

from ..pg import scratch_schema


def test_a_whole_run_over_real_tables() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            t, empty = f"{schema}.levels", f"{schema}.empty"
            async with maker() as s:
                await s.execute(
                    text(
                        f"CREATE TABLE {t} (ts timestamptz NOT NULL, source text, load float8, vol float8, "
                        f"note text, never float8)"
                    )
                )
                await s.execute(text(f"CREATE TABLE {empty} (ts timestamptz, note text)"))
                # 12 measured rows (load and vol filled), 12 projected (vol NULL), one old 'eod' row,
                # one NULL producer -- all inside the window but the eod row, which is after its end
                await s.execute(
                    text(
                        f"INSERT INTO {t} SELECT now() - make_interval(hours => g), 'measured', 1, 1, 'x', NULL "
                        f"FROM generate_series(1, 12) g"
                    )
                )
                await s.execute(
                    text(
                        f"INSERT INTO {t} SELECT now() - make_interval(hours => g), 'projected', 1, NULL, 'x', NULL "
                        f"FROM generate_series(1, 12) g"
                    )
                )
                await s.execute(text(f"INSERT INTO {t} VALUES (now(), 'eod', 1, 1, 'x', NULL)"))
                await s.execute(text(f"INSERT INTO {t} VALUES (now(), NULL, 1, 1, 'x', NULL)"))
                await s.commit()

            window = Window(days=30, min_rows=10)
            reads = Reads(window)
            async with maker() as s:
                assert await reads.columns(s, t) == ["ts", "load", "vol", "never"]  # text skipped
                assert await reads.columns(s, f"{schema}.nope") == []
                assert await reads.table_visible(s, empty) is True
                assert await reads.table_visible(s, f"{schema}.nope") is False
                per = await reads.counts(s, t, "ts", ["load", "vol"], part=("source", "projected"))
                assert per == {"__rows__": 10, "load": 1, "vol": 0}
                assert (await reads.counts(s, t, "ts", ["load"], part=("source", None)))["__rows__"] == 1
                assert await reads.has_undeclared(s, t, "source", "ts", ("measured", "projected", "eod")) is True

                watch = ColumnWatch(
                    {t: "ts", empty: "ts", f"{schema}.nope": "ts"},
                    window,
                    allow={f"{t}.never": "no producer yet"},
                    partition={t: ("source", ("measured", "projected", "eod"))},
                    not_written={t: {"projected": {"vol": "projections observe no volume"}}},
                    closed={t: (Closure("source", "eod", dt.date(2026, 1, 2), "retired"),)},
                )
                p = await run(s, watch, reads.io())
            assert p.status is Status.DOWN, p.detail
            m = p.metrics
            assert m["never_nonnull"] == []
            assert m["allowed"] == [f"{t}.never"]
            assert m["excluded"] == [f"{t}.vol@source=projected"]
            assert m["reopened_partitions"] == [f"{t}.*@source=eod"]
            assert m["undeclared_partitions"] == [f"{t}[source]"]
            assert (m["absent"], m["thin"]) == ([f"{schema}.nope"], [empty])
            assert p.detail.startswith("1 CLOSED producer era(s) carry rows AFTER their declared end")

    asyncio.run(main())
