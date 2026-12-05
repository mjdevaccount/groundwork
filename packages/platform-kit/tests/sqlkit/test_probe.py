"""sqlkit.probe without a database: identifiers validated, bad arguments refused, empty is free."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import pytest

from platform_kit.sqlkit.probe import SinkCheck, arm_lock_ceiling, latest_row_ages

NOW = dt.datetime(2026, 8, 18, 15, 0, tzinfo=dt.UTC)


class _Recorder:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def execute(self, stmt: Any, *_a: object) -> list[object]:
        self.sql.append(str(stmt))
        return []


@pytest.mark.parametrize("field", ["key", "schema", "table", "ts_col"])
def test_must_fire_an_unsafe_identifier_is_refused(field: str) -> None:
    good = {"key": "k", "schema": "s", "table": "t", "ts_col": "ts"}
    with pytest.raises(ValueError, match=f"sink {field}"):
        SinkCheck(**{**good, field: "x; DROP TABLE y"})


def test_no_checks_is_no_round_trip() -> None:
    s = _Recorder()
    assert asyncio.run(latest_row_ages(s, [], lookback=dt.timedelta(hours=1))) == {}
    assert s.sql == []


def test_duplicate_keys_a_bad_lookback_or_a_naive_now_are_refused() -> None:
    c = SinkCheck("k", "s", "t", "ts")
    s = _Recorder()
    with pytest.raises(ValueError, match="duplicate"):
        asyncio.run(latest_row_ages(s, [c, c], lookback=dt.timedelta(hours=1)))
    with pytest.raises(ValueError, match="lookback"):
        asyncio.run(latest_row_ages(s, [c], lookback=dt.timedelta(0)))
    with pytest.raises(TypeError, match="aware"):
        asyncio.run(latest_row_ages(s, [c], lookback=dt.timedelta(hours=1), now=NOW.replace(tzinfo=None)))
    assert s.sql == []


def test_every_read_is_bounded_and_the_default_now_is_used() -> None:
    s = _Recorder()
    got = asyncio.run(latest_row_ages(s, [SinkCheck("a", "s", "t", "ts")], lookback=dt.timedelta(hours=1)))
    assert got == {}
    assert ">= CAST(:lo AS timestamptz)" in s.sql[0] and "<= CAST(:hi AS timestamptz)" in s.sql[0]


@pytest.mark.parametrize("ms", [0, -5, True, 2.5, "250"])
def test_a_lock_ceiling_must_be_a_positive_int(ms: object) -> None:
    with pytest.raises(ValueError, match="positive int"):
        asyncio.run(arm_lock_ceiling(_Recorder(), ms=ms))  # type: ignore[arg-type]


def test_the_ceiling_statement() -> None:
    s = _Recorder()
    asyncio.run(arm_lock_ceiling(s, ms=80))
    assert s.sql == ["SET LOCAL lock_timeout = '80ms'"]
