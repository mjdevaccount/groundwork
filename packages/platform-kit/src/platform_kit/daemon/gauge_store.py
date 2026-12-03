"""The gauge store: one row per (daemon, name, labels), written by many processes, read by one render.

THE TABLE IS THE CALLER'S: its `schema.table` name is an argument (validated, because it is
interpolated); `ddl(table)` is the shape the statements expect, for a migration or a test.

ONE STATEMENT TEXT, TWO DRIVERS. The writers that run on an event loop hold an async session; a
writer on a plain thread (a streamer with no loop) holds a synchronous DB-API connection. Both run
the SAME statements through an executor the caller hands in, so this module imports no driver:

    Execute        sync  `(sql, params) -> rows`   e.g. a psycopg connection, `pyformat` binds
    AsyncExecute   async `(sql, params) -> rows`   e.g. `gauge_session.session_execute(session)`,
                                                   `named` binds

`statements(table, paramstyle)` renders every statement in either bind style from one template, so
the two writers cannot drift apart.

A `_total` ROW IS ADDED TO, NEVER SET. Its value is an INCREMENT (`gauges.Increments` turns a
process's running total into one), added to the stored count; a NULL on either side keeps the other
(stored NULL + 3 = 3, stored 5 + NULL = 5), never coerced to zero. Every other row is SET.

A row the exposition could not render is REFUSED before any statement runs (`row_params`, by
`gauges.shape_error`, the rule the render itself applies): the caller splits a batch with
`gauges.split_renderable` first, so one bad series does not cost the rest.

TRANSACTION-SCOPED TIMEOUTS. `GaugeStore.set_local_timeouts` bounds every later statement in the
caller's transaction with `set_config(..., true)`, which is `SET LOCAL`: it ends with the
transaction, so it is safe behind a transaction-pooling proxy. A startup `options=-c ...` is NOT: such
a proxy refuses the parameter and closes the connection, and a writer that logs nothing on that path
lands nothing, silently. Committing is always the caller's.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol

from platform_kit.daemon.gauges import Gauge, is_counter, shape_error
from platform_kit.sqlkit import qualified

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterable, Mapping, Sequence

__all__ = [
    "AsyncExecute",
    "AsyncGaugeStore",
    "Execute",
    "GaugeStore",
    "Paramstyle",
    "Row",
    "Statements",
    "ddl",
    "row_params",
    "statements",
]

#: One row as a driver returns it: daemon, name, labels (a dict or JSON text), value, observed_at.
Row = dict[str, Any]
#: `named` = `:name` (SQLAlchemy `text()`); `pyformat` = `%(name)s` (DB-API: psycopg, psycopg2).
Paramstyle = Literal["named", "pyformat"]


class Execute(Protocol):
    """Run one statement on the caller's connection, in the caller's transaction; -> the rows it
    returned as mappings ([] for a statement that returns none)."""

    def __call__(self, sql: str, params: Mapping[str, Any], /) -> Sequence[Mapping[str, Any]]: ...


class AsyncExecute(Protocol):
    """`Execute` for an event loop: the same contract, awaited."""

    def __call__(self, sql: str, params: Mapping[str, Any], /) -> Awaitable[Sequence[Mapping[str, Any]]]: ...


def ddl(table: str) -> str:
    """CREATE TABLE IF NOT EXISTS for the table these statements read and write."""
    t = qualified(table, "gauge table")
    return f"""
CREATE TABLE IF NOT EXISTS {t} (
    daemon      text             NOT NULL,
    name        text             NOT NULL,
    labels      jsonb            NOT NULL DEFAULT '{{}}'::jsonb,
    value       double precision,
    observed_at timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (daemon, name, labels)
)"""


@dataclass(frozen=True)
class Statements:
    """Every statement the store runs, rendered for one table and one bind style."""

    upsert: str  # SET a gauge row
    add: str  # ADD an increment to a counter row
    retire: str  # delete one series by its full key, RETURNING it
    prune: str  # delete every row observed before :cutoff, RETURNING them
    read_all: str  # every row, ordered (daemon, name, labels text)
    local_timeouts: str  # statement_timeout + lock_timeout for the rest of THIS transaction


_KEYS: Final = ("daemon", "name", "labels", "value", "observed_at", "cutoff", "ms")
_INSERT: Final = """
    INSERT INTO {t} (daemon, name, labels, value, observed_at)
    VALUES ({daemon}, {name}, CAST({labels} AS jsonb), {value}, {observed_at})
    ON CONFLICT (daemon, name, labels)
    DO UPDATE SET """


def statements(table: str, paramstyle: Paramstyle = "named") -> Statements:
    """The store's statements for `table`, binds spelled in `paramstyle`. One template per statement."""
    t = qualified(table, "gauge table")
    if paramstyle == "named":
        b = {k: f":{k}" for k in _KEYS}
    elif paramstyle == "pyformat":
        b = {k: f"%({k})s" for k in _KEYS}
    else:
        raise ValueError(f"paramstyle {paramstyle!r} is not 'named' or 'pyformat'")
    head = _INSERT.format(t=t, **b)
    return Statements(
        upsert=head + "value = EXCLUDED.value, observed_at = EXCLUDED.observed_at\n",
        add=head + f"value = COALESCE({t}.value + EXCLUDED.value, EXCLUDED.value, {t}.value),\n"
        "                  observed_at = EXCLUDED.observed_at\n",
        retire=f"""
    DELETE FROM {t}
    WHERE daemon = {b["daemon"]} AND name = {b["name"]} AND labels = CAST({b["labels"]} AS jsonb)
    RETURNING daemon, name, labels, observed_at
""",
        prune=f"""
    DELETE FROM {t}
    WHERE observed_at < {b["cutoff"]}
    RETURNING daemon, name, labels, observed_at
""",
        read_all=f"SELECT daemon, name, labels, value, observed_at FROM {t} ORDER BY daemon, name, labels::text",
        local_timeouts=f"SELECT set_config('statement_timeout', {b['ms']}, true), "
        f"set_config('lock_timeout', {b['ms']}, true)",
    )


def _labels_json(g: Gauge) -> str:
    # sort_keys: {"a":1,"b":2} and {"b":2,"a":1} are ONE series, as Prometheus treats them
    return json.dumps(g.labels or {}, sort_keys=True)


def row_params(daemon: str, g: Gauge, at: dt.datetime) -> dict[str, Any]:
    """The binds for writing `g` as `daemon` at `at`. A value None is written NULL (observed, unknown),
    never coerced. A row the exposition could not render raises ValueError: it never lands."""
    if (why := shape_error(daemon, g.name, g.labels or {})) is not None:
        raise ValueError(why)
    value = None if g.value is None else float(g.value)
    return {"daemon": daemon, "name": g.name, "labels": _labels_json(g), "value": value, "observed_at": at}


def _key_params(daemon: str, g: Gauge) -> dict[str, Any]:
    return {"daemon": daemon, "name": g.name, "labels": _labels_json(g)}


def _writes(
    sql: Statements, daemon: str, gauges: Iterable[Gauge], at: dt.datetime | None
) -> list[tuple[str, dict[str, Any]]]:
    """Every (statement, binds) of one upsert, built (so refused) BEFORE the first runs."""
    when = at or dt.datetime.now(dt.UTC)
    return [(sql.add if is_counter(g.name) else sql.upsert, row_params(daemon, g, when)) for g in gauges]


def _cutoff(older_than_s: float, now: dt.datetime | None) -> dict[str, Any]:
    return {"cutoff": (now or dt.datetime.now(dt.UTC)) - dt.timedelta(seconds=older_than_s)}


def _unrenderable(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The key binds of every row the exposition cannot render (labels decoded if they came as text)."""
    out: list[dict[str, Any]] = []
    for r in rows:
        raw = r["labels"]
        labels = json.loads(raw) if isinstance(raw, str) else raw
        if shape_error(r["daemon"], r["name"], labels) is not None:
            text = json.dumps(labels, sort_keys=True)
            out.append({"daemon": r["daemon"], "name": r["name"], "labels": text})
    return out


class GaugeStore:
    """The store over a SYNCHRONOUS executor (a thread with no event loop). The caller commits."""

    def __init__(self, execute: Execute, table: str, *, paramstyle: Paramstyle = "pyformat") -> None:
        self._x = execute
        self.sql: Statements = statements(table, paramstyle)

    def set_local_timeouts(self, seconds: float) -> None:
        """Bound every later statement in this transaction (SET LOCAL, transaction-pooler safe)."""
        self._x(self.sql.local_timeouts, {"ms": str(int(seconds * 1000))})

    def upsert(self, daemon: str, gauges: Iterable[Gauge], observed_at: dt.datetime | None = None) -> int:
        """Write every gauge at one observed_at (a `_total` value is an increment, ADDED); -> rows
        written. Raises ValueError, before any write, if one could not be rendered."""
        calls = _writes(self.sql, daemon, gauges, observed_at)
        for stmt, params in calls:
            self._x(stmt, params)
        return len(calls)

    def retire(self, daemon: str, series: Iterable[Gauge]) -> list[dict[str, Any]]:
        """Delete each named series of `daemon` (name + labels; the value is ignored); -> the rows
        actually deleted."""
        return [dict(r) for g in series for r in self._x(self.sql.retire, _key_params(daemon, g))]

    def read_all(self) -> list[dict[str, Any]]:
        """Every row, for the exposition."""
        return [dict(r) for r in self._x(self.sql.read_all, {})]

    def prune_older_than(self, older_than_s: float, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        """Delete every row observed more than `older_than_s` before `now`; -> the deleted rows."""
        return [dict(r) for r in self._x(self.sql.prune, _cutoff(older_than_s, now))]

    def prune_unrenderable(self) -> list[dict[str, Any]]:
        """Delete every row the exposition cannot render, at any age (it can never show, and every
        scrape counts it); judged by `shape_error`, the render's own rule. -> the deleted rows."""
        return [dict(r) for k in _unrenderable(self.read_all()) for r in self._x(self.sql.retire, k)]


class AsyncGaugeStore:
    """The store over an ASYNC executor (an event loop's session). The caller commits."""

    def __init__(self, execute: AsyncExecute, table: str, *, paramstyle: Paramstyle = "named") -> None:
        self._x = execute
        self.sql: Statements = statements(table, paramstyle)

    async def upsert(self, daemon: str, gauges: Iterable[Gauge], observed_at: dt.datetime | None = None) -> int:
        """`GaugeStore.upsert`, awaited."""
        calls = _writes(self.sql, daemon, gauges, observed_at)
        for stmt, params in calls:
            await self._x(stmt, params)
        return len(calls)

    async def retire(self, daemon: str, series: Iterable[Gauge]) -> list[dict[str, Any]]:
        """`GaugeStore.retire`, awaited."""
        gone: list[dict[str, Any]] = []
        for g in series:
            gone += [dict(r) for r in await self._x(self.sql.retire, _key_params(daemon, g))]
        return gone

    async def read_all(self) -> list[dict[str, Any]]:
        """`GaugeStore.read_all`, awaited."""
        return [dict(r) for r in await self._x(self.sql.read_all, {})]

    async def prune_older_than(self, older_than_s: float, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        """`GaugeStore.prune_older_than`, awaited."""
        return [dict(r) for r in await self._x(self.sql.prune, _cutoff(older_than_s, now))]

    async def prune_unrenderable(self) -> list[dict[str, Any]]:
        """`GaugeStore.prune_unrenderable`, awaited."""
        gone: list[dict[str, Any]] = []
        for k in _unrenderable(await self.read_all()):
            gone += [dict(r) for r in await self._x(self.sql.retire, k)]
        return gone
