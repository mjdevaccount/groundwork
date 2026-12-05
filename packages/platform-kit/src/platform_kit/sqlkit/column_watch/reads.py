"""The SQL reads of the column watch (`[sql]`): catalog, presence, undeclared producer, reopened era.

Each read is the CHEAPEST form of its own question, because the watch runs over every value table
daily on a shared database:

* the row floor is `count(*)` over a `LIMIT min_rows` subquery -- enough to answer "are there at
  least min_rows rows" and nothing more, so the number it returns is CAPPED at the floor and is
  not a table size;
* per column, `EXISTS (... WHERE col IS NOT NULL)`, which terminates on the first row for a
  healthy column (a per-column `count()` over the window defeats index-only plans and decompresses
  every chunk of a compressed hypertable); under the floor no column is asked at all;
* the undeclared-producer read is one EXISTS that terminates on the first offender, and counts a
  NULL producer as undeclared (it would otherwise be judged by nothing);
* the reopened read compares against the END of the closure's last day, from `day_end` -- a bare
  `date` bind casts at the session's time zone and moves the boundary.

Table names are the caller's declarations, validated by `sqlkit.qualified` before interpolation
(a bind cannot name a table); column names come from `information_schema` and are quoted. Every
value -- the window, a producer value, the declared set, the boundary -- is BOUND.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified
from platform_kit.sqlkit.column_watch.probe import Io, ScopeFn
from platform_kit.sqlkit.column_watch.scope import ScopeRules, classify_scope, unreadable
from platform_kit.sqlkit.column_watch.verdict import ROWS, Window

if TYPE_CHECKING:
    from platform_kit.sqlkit.column_watch.producers import Closure

#: the column types a never-non-NULL verdict is not asked of: free text, documents, ids, flags
DEFAULT_SKIP_TYPES: frozenset[str] = frozenset({"text", "jsonb", "json", "character varying", "uuid", "boolean"})

SQL_COLUMNS = """
    SELECT column_name FROM information_schema.columns
     WHERE table_schema = :s AND table_name = :t AND data_type <> ALL(CAST(:skip AS text[]))
     ORDER BY ordinal_position
"""

SQL_VISIBLE = """
    SELECT 1 FROM information_schema.tables
     WHERE table_schema = :s AND table_name = :t LIMIT 1
"""

#: {table}, {tcol} and {pcol} are interpolated (validated / quoted); :d and :declared are bound
SQL_UNDECLARED = """
    SELECT EXISTS (
        SELECT 1 FROM {table}
         WHERE {tcol} > now() - make_interval(days => :d)
           AND ({pcol} IS NULL
                OR NOT ({pcol} = ANY(CAST(:declared AS text[]))))
    ) AS p
"""

#: {table}, {pcol} and {tcol} are interpolated; :pv and :after are bound
SQL_REOPENED = """
    SELECT EXISTS (
        SELECT 1 FROM {table}
         WHERE {pcol} = :pv AND {tcol} >= :after
    ) AS p
"""


def utc_day_end(day: dt.date) -> dt.datetime:
    """The end of `day` in UTC (the next midnight): the default closure boundary.

    Args:
        day: a calendar day.

    Returns:
        An aware instant.
    """
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=dt.UTC)


def quote(name: str) -> str:
    """`name` as a double-quoted SQL identifier (an embedded quote doubled).

    Args:
        name: a column name.

    Returns:
        The quoted identifier.
    """
    return '"' + name.replace('"', '""') + '"'


def _split(table: str) -> tuple[str, str]:
    schema, name = table.split(".", 1)
    return schema, name


@dataclass(frozen=True)
class Reads:
    """The SQL `Io` over one window. Every method matches its `Io` slot's call shape.

    The window is the SAME `Window` the `ColumnWatch` judges with, never a second pair of numbers:
    a read that stops counting at one floor while the verdict judges at another turns a dead column
    into a clean one (the read returns no column keys under its own floor, and the run, judging at
    a lower one, would read every column as carrying values).

    Attributes:
        window: the window and row floor, shared with the `ColumnWatch`.
        skip_types: the `information_schema` data types never judged.
        day_end: a closure's last day -> the instant its era ends (default: UTC midnight after).
    """

    window: Window
    skip_types: Collection[str] = DEFAULT_SKIP_TYPES
    day_end: Callable[[dt.date], dt.datetime] = field(default=utc_day_end)

    async def columns(self, session: Any, table: str) -> list[str]:
        """The table's columns that are not a skipped type, in ordinal order; [] when unseen."""
        schema, name = _split(table)
        res = await session.execute(text(SQL_COLUMNS), {"s": schema, "t": name, "skip": sorted(self.skip_types)})
        return [r[0] for r in res.fetchall()]

    async def table_visible(self, session: Any, table: str) -> bool:
        """Does the table exist AND is it visible to the connecting role (information_schema is
        privilege-filtered, so an empty column list alone cannot tell the two apart)?"""
        schema, name = _split(table)
        res = await session.execute(text(SQL_VISIBLE), {"s": schema, "t": name})
        return res.scalar() is not None

    async def counts(
        self, session: Any, table: str, tcol: str, cols: list[str], *, part: tuple[str, Any] | None = None
    ) -> dict[str, int]:
        """`{ROWS: n, column: 0-or-1, ...}` over the window: PRESENCE, not counts.

        `ROWS` is capped at `min_rows`; under it no column is asked. `part=(column, value)` narrows
        both questions to one producer, the value BOUND (`None` becomes `IS NULL`, so the producers
        partition every row exactly once).
        """
        where = f"{quote(tcol)} > now() - make_interval(days => :d)"
        days, floor = self.window.days, self.window.min_rows
        params: dict[str, Any] = {"d": days}
        if part is not None:
            pcol, pval = part
            if pval is None:
                where += f" AND {quote(pcol)} IS NULL"
            else:
                where += f" AND {quote(pcol)} = :pv"
                params["pv"] = pval
        src = qualified(table)
        floor_sql = f'SELECT count(*) AS "{ROWS}" FROM (SELECT 1 FROM {src} WHERE {where} LIMIT {int(floor)}) q'
        res = await session.execute(text(floor_sql), params)
        out: dict[str, int] = {ROWS: int(res.scalar() or 0)}
        if out[ROWS] < floor:
            return out
        for c in cols:
            q = f'SELECT EXISTS (SELECT 1 FROM {src} WHERE {where} AND {quote(c)} IS NOT NULL) AS "p"'
            r = await session.execute(text(q), params)
            out[c] = 1 if r.scalar() else 0
        return out

    async def has_undeclared(self, session: Any, table: str, pcol: str, tcol: str, declared: tuple[str, ...]) -> bool:
        """Is any row in the window written by a producer value nobody declared (NULL included)?"""
        q = SQL_UNDECLARED.format(table=qualified(table), tcol=quote(tcol), pcol=quote(pcol))
        res = await session.execute(text(q), {"d": self.window.days, "declared": list(declared)})
        return bool(res.scalar())

    async def closed_reopened(self, session: Any, table: str, tcol: str, closure: Closure) -> bool:
        """True when a row of a CLOSED producer is stamped at or after the end of its last day."""
        q = SQL_REOPENED.format(table=qualified(table), pcol=quote(closure.column), tcol=quote(tcol))
        res = await session.execute(text(q), {"pv": closure.value, "after": self.day_end(closure.last_day)})
        return bool(res.scalar())

    def io(self, scope: ScopeFn | None = None) -> Io:
        """These reads as an `Io`, with an optional scope reader.

        Args:
            scope: the scope reader, or None.

        Returns:
            The `Io` a `run` takes.
        """
        return Io(
            columns=self.columns,
            table_visible=self.table_visible,
            counts=self.counts,
            has_undeclared=self.has_undeclared,
            closed_reopened=self.closed_reopened,
            scope=scope,
        )


#: Tables whose catalog row ESTIMATE (`reltuples`) is at least :floor, as `schema.table` in a
#: column `t`. NO TABLE IS SCANNED: the question is which tables carry enough rows to be worth a
#: decision, and an estimate answers it at zero cost on a shared database. System schemas are
#: excluded by `left()`, which needs no LIKE escape. A partitioned or extension-managed parent whose
#: own estimate is 0 (a hypertable parent) needs the caller's own statement: pass `sql=`.
SQL_TABLES_WITH_ROWS = """
    SELECT n.nspname || '.' || c.relname AS t
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r', 'p')
       AND left(n.nspname, 3) <> 'pg_'
       AND n.nspname <> 'information_schema'
       AND c.reltuples >= :floor
"""


def scope_probe(rules: ScopeRules, *, min_rows: int, sql: str = SQL_TABLES_WITH_ROWS) -> ScopeFn:
    """The `ScopeFn` for `Io.scope`: `classify_scope` over the live catalog.

    Args:
        rules: the recorded out-of-scope reasons and the backlog.
        min_rows: the row floor a table must reach to need a decision.
        sql: the tables-with-rows statement (one column `t`, bound `:floor`); the default reads
            plain catalog estimates.

    The read runs in a SAVEPOINT of its own: a failed statement aborts the whole transaction, and
    catching it without rolling back leaves the caller's transaction dead. AN UNREADABLE CATALOG IS
    `unreadable()` (None counts), never zeros: a zero would read as full coverage.
    """

    async def probe(session: Any, watched: set[str]) -> dict[str, Any]:
        try:
            async with session.begin_nested():
                rows = (await session.execute(text(sql), {"floor": int(min_rows)})).all()
        except Exception:
            return unreadable()
        return classify_scope({str(r[0]) for r in rows}, watched, rules)

    return probe
