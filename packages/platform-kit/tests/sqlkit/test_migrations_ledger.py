"""`sqlkit.migrations.ledger`: the classification table, the verdict, the watch reading, and the
probe's two blind states (both directions: each finding fires for its own reason; a clean tree passes)."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from platform_kit.sqlkit.migrations import files as mf
from platform_kit.sqlkit.migrations import ledger as ml
from platform_kit.watch.spec import Status

if TYPE_CHECKING:
    import pathlib

F = ml.FileEntry
R = ml.LedgerRow


def test_classification_table() -> None:
    files = [F(1, "a", "s1"), F(2, "b", "s2"), F(3, "c", "s3"), F(5, "e", "s5")]
    rows = [R(1, "a", "s1", "u"), R(2, "b", None, None), R(3, "c", "OTHER", "u"), R(4, "d", "s4", "u")]
    assert ml.classify(files, rows) == {1: "applied", 2: "unverifiable", 3: "edited", 4: "orphan", 5: "pending"}


def test_verdict_splits_pending_by_the_live_max_and_exits_1_on_any_finding() -> None:
    files = [F(1, "a", "s1"), F(2, "b", "s2"), F(4, "d", "s4")]
    rows = [R(1, "a", "s1", "u"), R(3, "c", "s3", "u")]
    v = ml.verdict(ml.classify(files, rows), files, rows)
    assert v["bundled_max"] == 4 and v["live_max"] == 3 and v["image_ahead"] is True
    assert v["pending_above_max"] == [4] and v["pending_below_max"] == [2] and v["orphan"] == [3]
    assert v["exit"] == 1 and v["unverifiable_under_contract"] == []


def test_a_clean_ledger_exits_0_and_a_hashless_row_is_not_a_finding() -> None:
    files = [F(1, "a", "s1"), F(20, "b", "s20")]
    rows = [R(1, "a", None, None), R(20, "b", "s20", "u")]
    v = ml.verdict(ml.classify(files, rows), files, rows, contract_from=20)
    assert v["exit"] == 0 and v["counts"] == {"applied": 1, "unverifiable": 1, "edited": 0, "pending": 0, "orphan": 0}
    p = ml.judge(files, rows, contract_from=20)
    assert p.status is Status.OK and p.detail == "1 applied + 1 legacy unverifiable, max 20 matches the image"


@pytest.mark.parametrize(
    ("files", "rows", "kw", "status", "detail"),
    [
        (
            [F(1, "a", "s1"), F(2, "b", "s2")],
            [R(1, "a", "s1", "u")],
            {},
            Status.DOWN,
            "image carries 2 but the ledger stops at 1 — the migrator did not run: pending [2]",
        ),
        # under the contract a gap is the outage ...
        (
            [F(20, "a", "s"), F(21, "b", "s"), F(22, "c", "s")],
            [R(20, "a", "s", "u"), R(22, "c", "s", "u")],
            {"contract_from": 20},
            Status.DOWN,
            "ledger and migrations/ disagree — pending_below_max [21] (a file below the live max is never "
            "applied; an orphan row has no file; an edited file is not what ran)",
        ),
        # ... below it the same gap is a record ...
        (
            [F(1, "a", "s"), F(2, "b", "s"), F(3, "c", "s")],
            [R(1, "a", "s", "u"), R(3, "c", "s", "u")],
            {"contract_from": 20},
            Status.WARN,
            "legacy files never recorded, below the live max so never applied: [2]",
        ),
        # ... and with no contract line at all, every gap is the outage
        (
            [F(1, "a", "s"), F(2, "b", "s"), F(3, "c", "s")],
            [R(1, "a", "s", "u"), R(3, "c", "s", "u")],
            {},
            Status.DOWN,
            "ledger and migrations/ disagree — pending_below_max [2] (a file below the live max is never "
            "applied; an orphan row has no file; an edited file is not what ran)",
        ),
        ([F(1, "a", "s")], [R(1, "a", "s", "u"), R(9, "z", "s", "u")], {}, Status.DOWN, "orphan [9]"),
        (
            [F(1, "a", "s")],
            [R(1, "a", "DIFF", "u")],
            {"tree": "sql/"},
            Status.DOWN,
            "ledger and sql/ disagree — edited [1]",
        ),
        (
            [F(1, "a", "s"), F(2, "b", "s"), F(20, "c", "s")],
            [R(1, "a", "s", "u"), R(20, "c", None, None)],
            {"contract_from": 20, "writer": "the tool"},
            Status.WARN,
            "rows at/after 20 with no sha256 (the tool skipped the columns?): [20]; legacy files never "
            "recorded, below the live max so never applied: [2]",
        ),
        (
            [F(20, "c", "s")],
            [R(20, "c", None, None)],
            {"contract_from": 20},
            Status.WARN,
            "rows at/after 20 with no sha256 (the migrator skipped the columns?): [20]",
        ),
    ],
)
def test_the_watch_names_each_finding(files, rows, kw, status, detail) -> None:
    p = ml.judge(files, rows, max_silence_h=24, **kw)
    assert p.status is status and detail in p.detail, p
    assert p.metrics["max_silence_h"] == 24


def test_max_silence_is_carried_only_when_given() -> None:
    assert "max_silence_h" not in ml.judge([F(1, "a", "s")], [R(1, "a", "s", "u")]).metrics


def test_list_files_hashes_bytes_and_ignores_non_migrations(tmp_path: pathlib.Path) -> None:
    body = b"-- 010_x\nSELECT 1;\r\n"
    (tmp_path / "010_x.sql").write_bytes(body)
    (tmp_path / "README.md").write_text("not a migration", encoding="utf-8")
    (tmp_path / ".baseline.txt").write_text("k|1", encoding="utf-8")
    (tmp_path / "011_Upper.sql").write_text("", encoding="utf-8")  # the migrator's rule refuses it
    assert ml.list_files(tmp_path) == [F(10, "x", hashlib.sha256(body).hexdigest())]
    assert mf.bundled_max(tmp_path) == 10 and mf.file_for(10, tmp_path) == tmp_path / "010_x.sql"
    assert mf.file_for(11, tmp_path) is None


def test_discover_orders_numerically(tmp_path: pathlib.Path) -> None:
    import re

    for n in ("105_b.sql", "99_a.sql"):
        (tmp_path / n).write_text("", encoding="utf-8")
    loose = re.compile(r"^(\d+)_([a-z_]+)\.sql$")
    assert [f.version for f in mf.discover(tmp_path, pattern=loose)] == [99, 105]


def test_report_lists_every_version_with_its_state() -> None:
    files = [F(1, "a", "s1"), F(2, "b", "s2")]
    rows = [R(1, "a", "s1", "who"), R(3, "gone", "s3", "who")]
    out = ml.report(files, rows)
    assert out["versions"] == [
        {"version": 1, "state": "applied", "slug": "a", "applied_by": "who", "sha256": "s1"},
        {"version": 2, "state": "pending", "slug": "b", "applied_by": None, "sha256": None},
        {"version": 3, "state": "orphan", "slug": "gone", "applied_by": "who", "sha256": "s3"},
    ]
    assert out["exit"] == 1 and out["orphan"] == [3]


async def test_probe_is_insufficient_without_a_tree_and_unknown_when_the_read_fails(tmp_path: pathlib.Path) -> None:
    async def rows() -> list[ml.LedgerRow]:
        return [R(1, "x", None, None)]

    async def broken() -> list[ml.LedgerRow]:
        raise RuntimeError("no route")

    p = await ml.probe(tmp_path / "absent", rows)
    assert p.status is Status.INSUFFICIENT and p.detail.startswith("absent/ not readable at ")
    p = await ml.probe(tmp_path, broken)
    assert p.status is Status.UNKNOWN and p.detail == "could not read the ledger (RuntimeError: no route)"
    (tmp_path / "001_x.sql").write_text("", encoding="utf-8")
    p = await ml.probe(tmp_path, rows, max_silence_h=6)
    assert p.status is Status.OK and p.metrics["max_silence_h"] == 6
