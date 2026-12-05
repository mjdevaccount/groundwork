"""scope_probe against a REAL Postgres: the default catalog statement executes, a table the test
fills is seen past the row floor, and a statement that fails leaves the caller's transaction alive."""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from platform_kit.sqlkit.column_watch import ScopeRules
from platform_kit.sqlkit.column_watch.reads import scope_probe

from ..pg import scratch_schema


def test_must_fire_a_filled_unwatched_table_is_undecided() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            full, small, watched = f"{schema}.full_t", f"{schema}.small_t", f"{schema}.watched_t"
            async with maker() as s:
                for t, n in ((full, 500), (small, 3), (watched, 500)):
                    await s.execute(text(f"CREATE TABLE {t} (x int)"))
                    await s.execute(text(f"INSERT INTO {t} SELECT g FROM generate_series(1, {n}) g"))
                    await s.execute(text(f"ANALYZE {t}"))
                await s.commit()
                probe = scope_probe(ScopeRules(backlog=frozenset({f"{schema}.gone_t"})), min_rows=100)
                got = await probe(s, {watched})
                mine = [t for t in got["undecided"] if t.startswith(f"{schema}.")]
                assert mine == [full], "the floor or the watched set was not applied"
                assert got["stale_backlog"] == [f"{schema}.gone_t"]

    asyncio.run(main())


def test_a_failing_statement_is_unreadable_and_the_transaction_survives() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, _schema), maker() as s:
            await s.execute(text("SELECT 1"))
            probe = scope_probe(ScopeRules(), min_rows=1, sql="SELECT no_such_column FROM pg_class")
            got = await probe(s, set())
            assert got["n_excused"] is None and got["n_backlog"] is None
            assert (await s.execute(text("SELECT 2"))).scalar() == 2, "the savepoint did not contain it"

    asyncio.run(main())
