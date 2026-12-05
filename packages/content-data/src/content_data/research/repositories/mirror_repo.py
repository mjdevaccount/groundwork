"""The WRITE side of the research mirror: a Postgres `research.*` schema, on a plain psycopg connection.

THE ONE WRITER of research.answers / docs / chunks / events / search_calls / score_log and of
research.sync_state. Every write is an ON CONFLICT upsert keyed on the source's own primary key, so
re-running after a failure converges rather than duplicating. The DDL is `mirror_schema.sql`
(idempotent, applied by `ensure_schema`) and ships in this package: the mirror's database is the
consumer's to choose, and is usually not one its own migrations build.

`research.sync_state` is the honest freshness signal: one row per mirrored table, `last_run` moved
by every attempt and `last_error` set by a failed one, so a reader can tell a stale mirror from a
quiet world.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from psycopg import Connection, Cursor, sql

from content_data.research.domain.mirror_specs import MirrorSpec

SCHEMA_FILE = Path(__file__).with_name("mirror_schema.sql")

_WATERMARK: Final = "SELECT watermark FROM research.sync_state WHERE table_name = %(t)s"

_RECORD_OK: Final = """
INSERT INTO research.sync_state (table_name, watermark, rows_synced, last_run, last_error)
VALUES (%(t)s, %(wm)s, %(n)s, now(), NULL)
ON CONFLICT (table_name) DO UPDATE SET
  watermark = EXCLUDED.watermark,
  rows_synced = research.sync_state.rows_synced + EXCLUDED.rows_synced,
  last_run = now(), last_error = NULL
"""

_RECORD_ERROR: Final = """
INSERT INTO research.sync_state (table_name, last_run, last_error)
VALUES (%(t)s, now(), %(err)s)
ON CONFLICT (table_name) DO UPDATE SET last_run = now(), last_error = EXCLUDED.last_error
"""

#: `last_error` keeps the head of the repr: enough to name the failure, bounded for a text column.
ERROR_CHARS = 500


def ensure_schema(conn: Connection[Any]) -> None:
    """Apply mirror_schema.sql (CREATE ... IF NOT EXISTS throughout) and commit."""
    conn.execute(SCHEMA_FILE.read_bytes())  # the package's own file: bytes, so no LiteralString to claim
    conn.commit()


def watermark(cur: Cursor[Any], target: str) -> str | None:
    cur.execute(_WATERMARK, {"t": target})
    row = cur.fetchone()
    return row[0] if row else None


def _table(target: str) -> sql.Composable:
    schema, _, name = target.partition(".")
    return sql.Identifier(schema, name)


def upsert(cur: Cursor[Any], spec: MirrorSpec, payload: Sequence[tuple[Any, ...]]) -> None:
    """Insert-or-update every row, keyed on the spec's primary key."""
    cols = spec.target_columns
    stmt = sql.SQL("INSERT INTO {tbl} ({cols}) VALUES ({vals}) ON CONFLICT ({pk}) DO UPDATE SET {sets}").format(
        tbl=_table(spec.target),
        cols=sql.SQL(", ").join(map(sql.Identifier, cols)),
        vals=sql.SQL(", ").join(sql.Placeholder() * len(cols)),
        pk=sql.Identifier(spec.pk),
        sets=sql.SQL(", ").join(
            sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in cols if c != spec.pk
        ),
    )
    cur.executemany(stmt, payload)


def reconcile(cur: Cursor[Any], spec: MirrorSpec, keep: Sequence[Any]) -> int:
    """Full mode: delete every mirrored row whose key SQLite no longer has. Returns rows deleted.

    Refuses an EMPTY keep-list: an empty read is far more likely a missing, locked or unmounted
    SQLite file than a corpus the operator emptied, and `<> ALL('{}')` would wipe the mirror."""
    if not keep:
        raise ValueError(f"{spec.target}: refusing a reconcile with nothing to keep")
    cur.execute(
        sql.SQL("DELETE FROM {tbl} WHERE {pk} <> ALL(%s)").format(tbl=_table(spec.target), pk=sql.Identifier(spec.pk)),
        (list(keep),),
    )
    return cur.rowcount


def record_ok(cur: Cursor[Any], target: str, wm: str | None, n: int) -> None:
    cur.execute(_RECORD_OK, {"t": target, "wm": wm, "n": n})


def record_error(cur: Cursor[Any], target: str, err: BaseException) -> None:
    cur.execute(_RECORD_ERROR, {"t": target, "err": repr(err)[:ERROR_CHARS]})
