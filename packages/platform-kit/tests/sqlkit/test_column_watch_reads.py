"""The column watch's SQL reads, through a recording session: the SHAPE of what reaches Postgres
(the cheap forms, the binds, the quoting). `test_column_watch_reads_pg.py` runs the same statements."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import pytest

from platform_kit.sqlkit.column_watch import ROWS, Closure, Window
from platform_kit.sqlkit.column_watch.reads import DEFAULT_SKIP_TYPES, SQL_UNDECLARED, Reads, quote, utc_day_end


class _Res:
    def __init__(self, value: Any) -> None:
        self._v = value

    def scalar(self) -> Any:
        return self._v

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [(v,) for v in self._v]


class _Session:
    """Answers each statement from `answer(sql)`; records (sql, params)."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.seen: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Res:
        sql = " ".join(str(stmt).split())
        self.seen.append((sql, params or {}))
        return _Res(self.answer(sql))


R = Reads(Window(days=30, min_rows=100))


def test_the_row_floor_stops_at_the_floor_and_each_column_is_one_exists() -> None:
    s = _Session(lambda sql: 500 if ROWS in sql else ("b" not in sql.split("AND")[-1]))
    out = asyncio.run(R.counts(s, "s.big", "ts", ["a", "b"]))
    assert out == {ROWS: 500, "a": 1, "b": 0}
    (floor, fp), *per_col = s.seen
    assert "LIMIT 100" in floor and "count(" in floor and fp == {"d": 30}
    assert len(per_col) == 2
    for q, _ in per_col:
        assert "EXISTS" in q.upper() and "COUNT(" not in q.upper()
    assert '"a" IS NOT NULL' in per_col[0][0]


def test_a_thin_table_costs_no_column_query_and_no_rows_reads_zero() -> None:
    s = _Session(lambda _sql: 3)
    assert asyncio.run(R.counts(s, "s.sparse", "ts", ["a", "b"])) == {ROWS: 3}
    assert len(s.seen) == 1
    assert asyncio.run(R.counts(_Session(lambda _sql: None), "s.sparse", "ts", ["a"])) == {ROWS: 0}


def test_a_producer_value_is_bound_and_a_null_producer_is_is_null() -> None:
    s = _Session(lambda sql: 100 if ROWS in sql else True)
    asyncio.run(R.counts(s, "s.t", "ts", ["a"], part=("source", "live'; drop")))
    floor, params = s.seen[0]
    assert '"source" = :pv' in floor and params["pv"] == "live'; drop" and "drop" not in floor
    s = _Session(lambda sql: 100 if ROWS in sql else True)
    asyncio.run(R.counts(s, "s.t", "ts", ["a"], part=("source", None)))
    assert '"source" IS NULL' in s.seen[0][0] and "pv" not in s.seen[0][1]


def test_identifiers_are_quoted_and_a_table_name_is_validated_before_interpolation() -> None:
    assert quote('we"ird') == '"we""ird"'
    with pytest.raises(ValueError, match=r"schema.table"):
        asyncio.run(R.counts(_Session(lambda _sql: 0), "s.t; drop table x", "ts", []))
    with pytest.raises(ValueError, match=r"schema.table"):
        asyncio.run(R.has_undeclared(_Session(lambda _sql: False), "Bad.Name", "p", "ts", ()))


def test_the_catalog_reads_bind_schema_table_and_the_skipped_types() -> None:
    s = _Session(lambda sql: ["ts", "a"] if "columns" in sql else None)
    assert asyncio.run(R.columns(s, "s.t")) == ["ts", "a"]
    assert s.seen[0][1] == {"s": "s", "t": "t", "skip": sorted(DEFAULT_SKIP_TYPES)}
    assert asyncio.run(R.table_visible(s, "s.t")) is False
    assert asyncio.run(R.table_visible(_Session(lambda _sql: 1), "s.t")) is True
    custom = Reads(Window(days=7, min_rows=10), skip_types=frozenset({"text"}))
    s = _Session(lambda _sql: [])
    asyncio.run(custom.columns(s, "s.t"))
    assert s.seen[0][1]["skip"] == ["text"]


def test_an_undeclared_producer_read_treats_null_as_undeclared_and_binds_the_set() -> None:
    assert "IS NULL" in SQL_UNDECLARED and "= ANY(CAST(:declared AS text[]))" in SQL_UNDECLARED
    s = _Session(lambda _sql: True)
    assert asyncio.run(R.has_undeclared(s, "s.t", "source", "ts", ("a", "b"))) is True
    sql, params = s.seen[0]
    assert '"source" IS NULL' in sql and '"ts" > now()' in sql and params == {"d": 30, "declared": ["a", "b"]}


def test_the_reopened_read_binds_the_end_of_the_last_day() -> None:
    cl = Closure("source", "eod", dt.date(2026, 6, 12), "retired")
    s = _Session(lambda _sql: False)
    assert asyncio.run(R.closed_reopened(s, "s.t", "snapshot_ts", cl)) is False
    ((sql, params),) = s.seen
    assert params == {"pv": "eod", "after": dt.datetime(2026, 6, 13, tzinfo=dt.UTC)}
    assert "eod" not in sql and '"snapshot_ts" >= :after' in sql
    zoned = Reads(Window(days=30, min_rows=100), day_end=lambda d: dt.datetime.combine(d, dt.time(23), tzinfo=dt.UTC))
    s = _Session(lambda _sql: True)
    assert asyncio.run(zoned.closed_reopened(s, "s.t", "ts", cl)) is True
    assert s.seen[0][1]["after"] == dt.datetime(2026, 6, 12, 23, tzinfo=dt.UTC)


def test_utc_day_end_is_the_next_midnight() -> None:
    assert utc_day_end(dt.date(2026, 12, 31)) == dt.datetime(2027, 1, 1, tzinfo=dt.UTC)


def test_io_binds_every_slot_and_the_scope() -> None:
    async def scope(_s: Any, _w: set[str]) -> dict[str, Any]:
        return {}

    io = R.io(scope)
    assert (io.columns, io.table_visible, io.counts) == (R.columns, R.table_visible, R.counts)
    assert (io.has_undeclared, io.closed_reopened, io.scope) == (R.has_undeclared, R.closed_reopened, scope)
    assert R.io().scope is None
