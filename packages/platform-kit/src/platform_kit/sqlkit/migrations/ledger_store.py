"""LedgerStore: the SQL over a migration ledger and its append-only events table (extra `[sql]`).

Read-mostly. The migrator (which runs BEFORE the application, usually on its own driver) is the one
writer of ledger rows and `apply` events; this store reads them for the ledger verdict, and its ONLY
writes are the rollback path's three (the block's DDL, the row DELETE, the `rollback` event), all
inside the caller's one transaction.

THE TABLES ARE THE CONSUMER'S: both schema-qualified names are arguments (validated: they are
interpolated). `ddl()` returns the shape the reads expect, for a consumer's migration or a test.
The two hash columns are PROBED, not assumed: on a database that has not added them yet the read
still answers (NULL = unverifiable), because that gap is exactly what the verdict exists to name.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified
from platform_kit.sqlkit.migrations.ledger import LedgerRow

#: The two columns a hash-recording ledger adds to the base (version, slug, applied_at) shape.
HASH_COLUMNS: frozenset[str] = frozenset({"sha256", "applied_by"})


def ddl(table: str, events_table: str) -> list[str]:
    """CREATE TABLE IF NOT EXISTS for the ledger and its events table, the shape this store reads.
    `event` is one of apply / rollback / backfill; `applied_by` is the session's `current_user`."""
    t = qualified(table, "ledger table")
    e = qualified(events_table, "ledger events table")
    return [
        f"""CREATE TABLE IF NOT EXISTS {t} (
    version     integer     PRIMARY KEY,
    slug        text        NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now(),
    sha256      text,
    applied_by  text
)""",
        f"""CREATE TABLE IF NOT EXISTS {e} (
    id          bigserial   PRIMARY KEY,
    version     integer     NOT NULL,
    event       text        NOT NULL CHECK (event IN ('apply', 'rollback', 'backfill')),
    at          timestamptz NOT NULL DEFAULT now(),
    sha256      text,
    applied_by  text
)""",
    ]


class LedgerStore:
    def __init__(self, session: Any, table: str, events_table: str) -> None:
        self._s = session
        self.table: str = qualified(table, "ledger table")
        self.events_table: str = qualified(events_table, "ledger events table")

    async def columns(self) -> set[str]:
        """The ledger table's column names (`pg_catalog`, not `information_schema`, which is
        privilege-filtered: a read-only role would see no columns and read the ledger as hashless)."""
        schema, name = self.table.split(".")
        res = await self._s.execute(
            text(
                "SELECT a.attname FROM pg_catalog.pg_attribute a "
                "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relname = :name AND a.attnum > 0 AND NOT a.attisdropped"
            ),
            {"schema": schema, "name": name},
        )
        return {str(r[0]) for r in res.all()}

    async def rows(self) -> list[LedgerRow]:
        """Every ledger row, in version order; sha256/applied_by read NULL when the columns are absent."""
        if await self.columns() >= HASH_COLUMNS:
            sql = f"SELECT version, slug, sha256, applied_by FROM {self.table} ORDER BY version"
        else:
            sql = (
                "SELECT version, slug, CAST(NULL AS text) AS sha256, CAST(NULL AS text) AS applied_by "
                f"FROM {self.table} ORDER BY version"
            )
        res = await self._s.execute(text(sql))
        return [LedgerRow(int(r.version), str(r.slug), r.sha256, r.applied_by) for r in res.all()]

    async def max_version(self) -> int | None:
        """`max(version)`, None when the ledger is empty."""
        v = (await self._s.execute(text(f"SELECT max(version) FROM {self.table}"))).scalar()
        return None if v is None else int(v)

    async def live_max(self) -> int:
        """`max(version)`, 0 when the ledger is empty: an empty ledger's max is 0 by definition."""
        v = await self.max_version()
        return 0 if v is None else v

    # -- the rollback path: three writes, one transaction (the caller's), one caller ----------------

    async def execute_ddl(self, statements: list[str], lock_timeout: str) -> None:
        """Run a rollback block's statements in order under a transaction-local `lock_timeout`
        (`set_config(..., true)` == SET LOCAL, but bindable). The statements run on the driver
        connection, past bind-parameter parsing, so a `::text` cast or a plpgsql `:=` in a block is
        never read as a `:name` bind."""
        await self._s.execute(text("SELECT set_config('lock_timeout', :lt, true)"), {"lt": lock_timeout})
        conn = await self._s.connection()
        for stmt in statements:
            await conn.exec_driver_sql(stmt)

    async def delete_row(self, version: int) -> int:
        """Remove the ledger row so the next migrate run re-applies the file. Returns rows deleted."""
        res = await self._s.execute(text(f"DELETE FROM {self.table} WHERE version = :v"), {"v": version})
        return int(res.rowcount or 0)

    async def insert_event(self, version: int, event: str, sha256: str | None) -> None:
        """One append-only audit row; `applied_by` is the session's `current_user`."""
        await self._s.execute(
            text(
                f"INSERT INTO {self.events_table} (version, event, sha256, applied_by) "
                "VALUES (:v, :e, :s, current_user)"
            ),
            {"v": version, "e": event, "s": sha256},
        )
