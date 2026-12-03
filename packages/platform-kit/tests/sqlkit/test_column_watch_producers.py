"""The per-producer pass and the closed-era watch, driven with injected fakes (no database)."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

from platform_kit.sqlkit.column_watch import (
    ROWS,
    Closure,
    PartitionJob,
    PartitionResult,
    judge_partitions,
    not_written_keys,
    partition_key,
    unwritten_by_every_live_producer,
    watch_closures,
)

T = "s.levels"
FLOOR = 100


def _job(**kw: Any) -> PartitionJob:
    base: dict[str, Any] = {
        "table": T,
        "tcol": "ts",
        "cols": ["ts", "a", "b"],
        "pcol": "source",
        "declared": ("live", "replay"),
        "closed": frozenset(),
        "table_dead": [],
        "omits": {},
    }
    base.update(kw)
    return PartitionJob(**base)


def _counts(by_producer: dict[str, dict[str, int]], asked: list[str]) -> Any:
    async def counts(
        _session: Any, _table: str, _tcol: str, _cols: list[str], *, part: tuple[str, Any]
    ) -> dict[str, int]:
        asked.append(part[1])
        return by_producer[part[1]]

    return counts


async def _never(*_a: Any) -> bool:
    return False


async def _always(*_a: Any) -> bool:
    return True


def _judge(
    job: PartitionJob, counts: Any, *, allow: dict[str, str] | None = None, undeclared: Any = _never
) -> PartitionResult:
    return asyncio.run(
        judge_partitions(None, job, counts=counts, has_undeclared=undeclared, allow=allow or {}, min_rows=FLOOR)
    )


def test_a_not_written_column_is_excluded_not_dead() -> None:
    counts = _counts({"live": {ROWS: FLOOR, "a": 0, "b": 5}, "replay": {ROWS: FLOOR, "a": 0, "b": 0}}, [])
    out = _judge(_job(omits={"live": {"a": "live never writes a"}}), counts)
    assert out.excluded == [partition_key(T, "a", "source", "live")]
    assert sorted(out.dead) == [partition_key(T, "a", "source", "replay"), partition_key(T, "b", "source", "replay")]


def test_a_closed_producer_is_never_asked_and_never_declared_evaluable() -> None:
    asked: list[str] = []
    out = _judge(_job(closed=frozenset({"replay"})), _counts({"live": {ROWS: FLOOR, "a": 1, "b": 1}}, asked))
    assert asked == ["live"]
    assert not any("replay" in k for k in out.declared | out.judged)
    assert out.declared == {partition_key(T, "a", "source", "live"), partition_key(T, "b", "source", "live")}


def test_zero_rows_is_unseen_and_a_handful_is_thin_and_neither_is_judged() -> None:
    out = _judge(_job(), _counts({"live": {ROWS: 0}, "replay": {ROWS: FLOOR - 1}}, []))
    assert out.unseen == [partition_key(T, "*", "source", "live")]
    assert out.thin == [partition_key(T, "*", "source", "replay")]
    assert out.judged == set() and out.dead == []


def test_a_table_wide_dead_column_is_suppressed_unless_an_allow_entry_is_doing_work() -> None:
    counts = _counts({"live": {ROWS: FLOOR, "a": 0, "b": 0}, "replay": {ROWS: FLOOR, "a": 0, "b": 1}}, [])
    allowed = partition_key(T, "a", "source", "live")
    b_live = partition_key(T, "b", "source", "replay").replace("replay", "live")
    out = _judge(_job(table_dead=["a"]), counts, allow={allowed: "why", b_live: "why"})
    assert sorted(out.allowed) == sorted([allowed, b_live])
    assert out.dead == []


def test_an_undeclared_value_is_one_finding_per_table() -> None:
    out = _judge(_job(), _counts({"live": {ROWS: 0}, "replay": {ROWS: 0}}, []), undeclared=_always)
    assert out.undeclared == [f"{T}[source]"]


def test_absorb_unions_every_list_and_set() -> None:
    a = PartitionResult(dead=["x"], judged={"j1"}, declared={"d1"})
    a.absorb(
        PartitionResult(
            dead=["y"],
            allowed=["al"],
            excluded=["e"],
            thin=["t"],
            unseen=["u"],
            undeclared=["n"],
            judged={"j2"},
            declared={"d2"},
        )
    )
    assert (a.dead, a.allowed, a.excluded, a.thin, a.unseen, a.undeclared) == (
        ["x", "y"],
        ["al"],
        ["e"],
        ["t"],
        ["u"],
        ["n"],
    )
    assert a.judged == {"j1", "j2"} and a.declared == {"d1", "d2"}


def test_a_column_every_live_producer_cannot_write_is_their_fact_not_a_finding() -> None:
    part = {T: ("source", ("live", "replay", "old"))}
    nw = {T: {"live": {"a": "r"}, "replay": {"a": "r", "b": "r"}}}
    closed = frozenset({"old"})
    assert unwritten_by_every_live_producer(T, "a", part, closed, nw)
    assert not unwritten_by_every_live_producer(T, "b", part, closed, nw), "one lane's declaration soaks up nothing"
    assert not unwritten_by_every_live_producer("s.other", "a", part, closed, nw), "an unpartitioned table"
    assert not unwritten_by_every_live_producer(T, "a", part, frozenset({"live", "replay", "old"}), nw), (
        "no live producer"
    )


def test_not_written_keys_marks_an_unpartitioned_table_unevaluable() -> None:
    keys = not_written_keys({T: {"live": {"a": "r"}}, "s.other": {"p": {"c": "r"}}}, {T: ("source", ("live",))})
    assert keys == [f"{T}.a@source=live", "s.other.c@?=p"]


def test_partition_key_spells_a_null_producer() -> None:
    assert partition_key(T, "a", "source", None) == f"{T}.a@source=(null)"


def test_every_closed_era_is_published_whole_with_its_reopened_flag() -> None:
    seen: list[str] = []

    async def reopened(_s: Any, table: str, tcol: str, cl: Closure) -> bool:
        seen.append(f"{table}:{tcol}:{cl.value}")
        return cl.value == "eod"

    eras = (
        Closure("source", "eod", dt.date(2026, 6, 12), "retired"),
        Closure("source", "old", dt.date(2025, 1, 2), "older"),
    )
    out = asyncio.run(watch_closures(None, T, "ts", eras, reopened=reopened))
    assert out == {
        f"{T}.*@source=eod": {"last_day": "2026-06-12", "reason": "retired", "reopened": True},
        f"{T}.*@source=old": {"last_day": "2025-01-02", "reason": "older", "reopened": False},
    }
    assert seen == [f"{T}:ts:eod", f"{T}:ts:old"]
    assert asyncio.run(watch_closures(None, T, "ts", (), reopened=reopened)) == {}
