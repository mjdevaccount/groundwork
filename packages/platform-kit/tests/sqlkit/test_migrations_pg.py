"""The `[sql]` halves against a REAL Postgres: the ledger reads (with and without the hash columns),
the rollback's one transaction both ways, and the catalog listing both ways (a replay-equal schema
lists the same lines; hand DDL and a hand GRANT each surface as a named line).

A faked store proves the caller, never the statement. The TimescaleDB kinds need the extension, which
the plain `postgres` image lacks: the consumer's own replay test runs them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from platform_kit.sqlkit.migrations import catalog as cg
from platform_kit.sqlkit.migrations import ledger as ml
from platform_kit.sqlkit.migrations import rollback as rb
from platform_kit.sqlkit.migrations.catalog_store import POSTGRES_SQL, TIMESCALE_SQL, catalog_lines
from platform_kit.sqlkit.migrations.ledger_store import LedgerStore, ddl

from ..pg import scratch_schema

if TYPE_CHECKING:
    import pathlib


async def test_the_ledger_reads_answer_before_and_after_the_hash_columns_exist() -> None:
    async with scratch_schema() as (maker, schema):
        table, events = f"{schema}.ledger", f"{schema}.ledger_events"
        async with maker() as s:
            await s.execute(text(f"CREATE TABLE {table} (version integer PRIMARY KEY, slug text NOT NULL, "
                                 "applied_at timestamptz NOT NULL DEFAULT now())"))  # fmt: skip
            await s.commit()
            store = LedgerStore(s, table, events)
            assert await store.rows() == [] and await store.max_version() is None and await store.live_max() == 0
            await s.execute(text(f"INSERT INTO {table} (version, slug) VALUES (1, 'init')"))
            assert await store.rows() == [ml.LedgerRow(1, "init", None, None)]  # pre-hash ledger: unverifiable
            await s.commit()
        async with maker() as s:
            for stmt in ddl(table, events):  # IF NOT EXISTS: the base table stays; add the columns by hand
                await s.execute(text(stmt))
            await s.execute(text(f"ALTER TABLE {table} ADD COLUMN sha256 text, ADD COLUMN applied_by text"))
            await s.execute(text(f"INSERT INTO {table} VALUES (2, 'two', now(), 'abc', current_user)"))
            await s.commit()
            store = LedgerStore(s, table, events)
            assert {"sha256", "applied_by"} <= await store.columns()
            rows = await store.rows()
            assert [(r.version, r.sha256) for r in rows] == [(1, None), (2, "abc")] and rows[1].applied_by
            assert await store.live_max() == 2


async def test_rollback_moves_the_ledger_in_one_transaction_and_a_failure_leaves_it(tmp_path: pathlib.Path) -> None:
    async with scratch_schema() as (maker, schema):
        table, events = f"{schema}.ledger", f"{schema}.ledger_events"
        (tmp_path / "007_probe.sql").write_text(
            f"-- ROLLBACK-BEGIN\n-- DROP TABLE {schema}.probe;\n-- ROLLBACK-END\n"
            f"CREATE TABLE {schema}.probe (id int);\n",
            encoding="utf-8",
        )
        (tmp_path / "008_bad.sql").write_text(
            f"-- ROLLBACK-BEGIN\n-- DROP TABLE {schema}.bad;\n-- DROP TABLE {schema}.never_was;\n-- ROLLBACK-END\n",
            encoding="utf-8",
        )
        async with maker() as s:
            for stmt in ddl(table, events):
                await s.execute(text(stmt))
            await s.execute(text(f"CREATE TABLE {schema}.probe (id int)"))
            await s.execute(
                text(f"INSERT INTO {table} (version, slug, sha256, applied_by) VALUES (7, 'probe', 'x', 'u')")
            )
            await s.commit()

        r = rb.Rollback(tmp_path, "2s")
        out: list[str] = []
        async with maker() as s:
            assert await r.run(s, LedgerStore(s, table, events), 7, plan=False, out=out.append) == rb.EXIT_DONE
        async with maker() as s:
            assert (await s.execute(text(f"SELECT to_regclass('{schema}.probe')"))).scalar() is None
            assert (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar() == 0
            ev = (await s.execute(text(f"SELECT version, event, sha256, applied_by FROM {events}"))).one()
            assert (ev.version, ev.event) == (7, "rollback") and len(ev.sha256) == 64 and ev.applied_by

            await s.execute(text(f"CREATE TABLE {schema}.bad (id int)"))
            await s.execute(text(f"INSERT INTO {table} (version, slug) VALUES (8, 'bad')"))
            await s.commit()
        async with maker() as s:
            assert await r.run(s, LedgerStore(s, table, events), 8, plan=False, out=out.append) == rb.EXIT_FAILED
        assert out[-1].startswith("FAILED, transaction rolled back, ledger untouched")
        async with maker() as s:
            assert (await s.execute(text(f"SELECT to_regclass('{schema}.bad')"))).scalar() is not None
            assert (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar() == 1
            assert (await s.execute(text(f"SELECT count(*) FROM {events}"))).scalar() == 1


async def _lines(maker, schemas: list[str]) -> list[str]:
    async with maker() as s:
        return await catalog_lines(s, schemas, timescale=False)


async def test_the_catalog_listing_is_deterministic_and_names_hand_ddl_and_a_hand_grant() -> None:
    assert "timescaledb_information" in TIMESCALE_SQL and "timescaledb_information" not in POSTGRES_SQL
    async with scratch_schema() as (maker, schema):
        async with maker() as s:
            await s.execute(text(f"CREATE TABLE {schema}.thing (id integer PRIMARY KEY, note text DEFAULT 'x')"))
            await s.execute(text(f"CREATE INDEX thing_note ON {schema}.thing (note)"))
            await s.execute(text(f"CREATE VIEW {schema}.v AS SELECT id FROM {schema}.thing"))
            await s.execute(text(f"CREATE FUNCTION {schema}.f(a int) RETURNS int LANGUAGE sql AS 'SELECT a + 1'"))
            await s.commit()
        first = await _lines(maker, [schema])
        assert first == await _lines(maker, [schema]) == sorted(first)
        kinds = {ln.split("|", 1)[0] for ln in first}
        assert {"table", "column", "index", "constraint", "view", "function"} <= kinds
        assert f"table|{schema}.thing|r|p" in first
        assert f"column|{schema}.thing.id|integer|NOTNULL|-|" in first
        assert await _lines(maker, ["no_such_schema"]) == []

        async with maker() as s:
            await s.execute(text(f"ALTER TABLE {schema}.thing ADD COLUMN hand text"))
            await s.execute(text(f"GRANT SELECT ON {schema}.thing TO PUBLIC"))
            await s.commit()
        d = cg.compare(await _lines(maker, [schema]), first, [])
        assert d.live_only == [f"column|{schema}.thing.hand|text|NULLABLE|-|", f"grant|{schema}.thing|PUBLIC|R"]
        assert d.snapshot_only == []
