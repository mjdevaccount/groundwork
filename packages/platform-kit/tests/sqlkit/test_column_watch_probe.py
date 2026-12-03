"""One whole run over fake reads: every table state, every declaration kind, and the published evidence."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import pytest

from platform_kit.sqlkit.column_watch import ROWS, Closure, ColumnWatch, Io, Window, run
from platform_kit.watch.spec import Status

W = Window(days=30, min_rows=100)
LV = "s.levels"


class _Fake:
    """Reads served from dicts; each call is recorded so a test can say what was (not) asked."""

    def __init__(
        self,
        cols: dict[str, list[str]],
        table: dict[str, dict[str, int]],
        part: dict[str, dict[str, int]] | None = None,
        *,
        visible: frozenset[str] = frozenset(),
        undeclared: bool = False,
        reopened: bool = False,
    ) -> None:
        self.cols, self.table, self.part = cols, table, part or {}
        self.visible, self.undeclared, self.reopened = visible, undeclared, reopened
        self.calls: list[tuple[Any, ...]] = []

    async def columns(self, _s: Any, table: str) -> list[str]:
        return list(self.cols.get(table, []))

    async def table_visible(self, _s: Any, table: str) -> bool:
        return table in self.visible

    async def counts(self, _s: Any, table: str, tcol: str, cols: list[str], *, part: Any = None) -> dict[str, int]:
        self.calls.append(("counts", table, tcol, tuple(cols), part))
        return dict(self.table[table]) if part is None else dict(self.part[part[1]])

    async def has_undeclared(self, _s: Any, table: str, pcol: str, tcol: str, declared: tuple[str, ...]) -> bool:
        self.calls.append(("undeclared", table, pcol, tcol, declared))
        return self.undeclared

    async def closed_reopened(self, _s: Any, table: str, tcol: str, cl: Closure) -> bool:
        return self.reopened

    def io(self, scope: Any = None) -> Io:
        return Io(self.columns, self.table_visible, self.counts, self.has_undeclared, self.closed_reopened, scope)


def _go(watch: ColumnWatch, fake: _Fake, scope: Any = None) -> Any:
    return asyncio.run(run(None, watch, fake.io(scope)))


def test_a_dead_column_pages_and_the_allow_list_is_published_not_just_subtracted() -> None:
    fake = _Fake(
        {"s.fs": ["ts", "spot", "iv", "comp"], "s.thin": ["ts", "a"]},
        {"s.fs": {ROWS: 100, "ts": 1, "spot": 1, "iv": 0, "comp": 0}, "s.thin": {ROWS: 7}},
    )
    watch = ColumnWatch({"s.fs": "ts", "s.thin": "ts"}, W, allow={"s.fs.comp": "by design"})
    p = _go(watch, fake)
    assert p.status is Status.DOWN and p.detail.startswith("1 column(s) with rows but NO values in 30d: s.fs.iv.")
    m = p.metrics
    assert (m["never_nonnull"], m["allowed"], m["n_allowed"], m["thin"]) == (["s.fs.iv"], ["s.fs.comp"], 1, ["s.thin"])
    assert m["rows_upto_floor"] == {"s.fs": 100, "s.thin": 7}
    assert m["suppressions"] == {"stale": [], "phantom": [], "unjudged": []}
    assert m["scope_coverage"] is None and m["n_watched"] == 2 and m["scope"] == ["s.fs", "s.thin"]


def test_an_empty_column_list_is_split_into_absent_and_unreadable_and_neither_is_read() -> None:
    fake = _Fake({"s.ok": ["a"]}, {"s.ok": {ROWS: 100, "a": 1}}, visible=frozenset({"s.unread"}))
    p = _go(ColumnWatch({"s.ok": "ts", "s.gone": "ts", "s.unread": "ts"}, W), fake)
    assert p.status is Status.DOWN and p.detail.startswith("1 watched table(s) DO NOT EXIST: s.gone.")
    assert (p.metrics["absent"], p.metrics["unreadable"]) == (["s.gone"], ["s.unread"])
    assert [c[1] for c in fake.calls] == ["s.ok"], "a table with no columns was read"
    # the window column is always part of the read, even when the catalog skipped its type
    assert fake.calls[0][3] == ("a", "ts")


def test_the_partitioned_pass_with_not_written_a_closed_era_and_a_scope_reader() -> None:
    fake = _Fake(
        {LV: ["ts", "load", "surface", "vol"]},
        {LV: {ROWS: 100, "ts": 1, "load": 1, "surface": 1, "vol": 0}},
        {
            "measured": {ROWS: 100, "ts": 1, "load": 1, "surface": 0, "vol": 0},
            "projected": {ROWS: 100, "ts": 1, "load": 0, "surface": 1, "vol": 0},
        },
        reopened=False,
    )
    watch = ColumnWatch(
        {LV: "ts"},
        W,
        allow={f"{LV}.load@source=projected": "known"},
        partition={LV: ("source", ("measured", "projected", "eod"))},
        not_written={LV: {"measured": {"surface": "r", "vol": "r"}, "projected": {"vol": "r"}}},
        closed={LV: (Closure("source", "eod", dt.date(2026, 6, 12), "retired"),)},
    )
    seen: list[set[str]] = []

    async def scope(_s: Any, watched: set[str]) -> dict[str, Any]:
        seen.append(watched)
        return {"stale_backlog": [], "undecided": [], "n_backlog": 2}

    p = _go(watch, fake, scope)
    # vol is NULL on every live producer, and each declares it: their fact, not a finding
    assert p.status is Status.OK, p.detail
    assert p.detail == (
        "every value column carries values in 30d across 1 table(s), 1 of them per producer; "
        "1 suppressed by the allow list; 3 not written by construction; 1 closed era(s) held shut; "
        "2 table(s) not yet in scope"
    )
    m = p.metrics
    assert m["excluded"] == sorted(
        [f"{LV}.surface@source=measured", f"{LV}.vol@source=measured", f"{LV}.vol@source=projected"]
    )
    assert m["exclusions"] == {"stale": [], "phantom": [], "unjudged": []}
    assert m["partitioned"] == {
        LV: {"column": "source", "declared": ["measured", "projected", "eod"], "closed": ["eod"]}
    }
    assert m["closed_partitions"] == {
        f"{LV}.*@source=eod": {"last_day": "2026-06-12", "reason": "retired", "reopened": False}
    }
    assert seen == [{LV}] and m["scope_coverage"] == {"stale_backlog": [], "undecided": [], "n_backlog": 2}
    asked = [c[4][1] for c in fake.calls if c[0] == "counts" and c[4] is not None]
    assert asked == ["measured", "projected"], "a closed producer was judged in the window"


def test_a_declaration_that_stopped_being_true_is_down() -> None:
    fake = _Fake(
        {LV: ["ts", "vol"]},
        {LV: {ROWS: 100, "vol": 1}},
        {"measured": {ROWS: 100, "vol": 1}},
        reopened=True,
        undeclared=True,
    )
    watch = ColumnWatch(
        {LV: "ts"},
        W,
        partition={LV: ("source", ("measured", "eod"))},
        not_written={LV: {"measured": {"vol": "r"}}},
        closed={LV: (Closure("source", "eod", dt.date(2026, 6, 12), "retired"),)},
    )
    p = _go(watch, fake)
    assert p.status is Status.DOWN and p.detail.startswith("1 CLOSED producer era(s) carry rows AFTER")
    assert p.metrics["reopened_partitions"] == [f"{LV}.*@source=eod"]
    assert p.metrics["exclusions"]["stale"] == [f"{LV}.vol@source=measured"]
    assert p.metrics["undeclared_partitions"] == [f"{LV}[source]"]


def test_a_partitioned_table_that_is_thin_is_never_asked_per_producer() -> None:
    fake = _Fake({LV: ["ts", "a"]}, {LV: {ROWS: 3}})
    p = _go(ColumnWatch({LV: "ts"}, W, partition={LV: ("source", ("x",))}), fake)
    assert p.status is Status.INSUFFICIENT and p.metrics["partitioned"][LV]["closed"] == []
    assert [c[0] for c in fake.calls] == ["counts"]


def test_a_watched_name_no_read_could_interpolate_is_refused_at_configuration() -> None:
    with pytest.raises(ValueError, match="watched table"):
        ColumnWatch({"s.ok": "ts", "S.Mixed": "ts"}, W)
    assert hash(ColumnWatch({"s.ok": "ts"}, W)) is not None
