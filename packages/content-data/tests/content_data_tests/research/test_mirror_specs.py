"""The research mirror's pure half (domain/mirror_specs.py) and its SQLite read, on a REAL temp file."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from content_data.research.domain import mirror_specs as S
from content_data.research.repositories import mirror_source_repo as src


def test_ts_normalises_the_three_shapes_and_never_invents_now() -> None:
    assert S.ts(0) == dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    assert S.ts("2026-12-03T01:02:03Z") == dt.datetime(2026, 12, 3, 1, 2, 3, tzinfo=dt.UTC)
    assert S.ts("2026-12-03 01:02:03") == dt.datetime(2026, 12, 3, 1, 2, 3, tzinfo=dt.UTC)  # naive = UTC
    assert S.ts(None) is None and S.ts("") is None
    assert S.ts("yesterday-ish") is None  # unparseable is NULL, never "now"


def test_js_keeps_json_and_wraps_legacy_text() -> None:
    assert S.js('["AAA"]') == '["AAA"]'
    assert json.loads(S.js("AAA,BBB") or "") == ["AAA,BBB"]  # not JSON: kept, one element
    assert S.js(["A"]) == '["A"]'
    assert S.js(None) is None and S.js("") is None


def test_wm_key_compares_ids_numerically_and_timestamps_as_text() -> None:
    # the 2026-08 bug: max() over TEXT ids picked '999' over '4580'
    assert max(["999", "4580", "1"], key=S.wm_key) == "4580"
    assert max(["2026-12-02T23:00:00", "2026-12-03T00:00:00"], key=S.wm_key) == "2026-12-03T00:00:00"


def test_advance_takes_the_greatest_watermark_and_full_mode_keeps_none() -> None:
    answers = next(s for s in S.SPECS if s.target == "research.answers")
    assert answers.advance([{"id": 999}, {"id": 4580}, {"id": 12}], "998") == "4580"
    assert answers.advance([], "7") == "7"
    docs = next(s for s in S.SPECS if s.target == "research.docs")
    assert docs.advance([{"id": 5}], None) is None


def test_payload_converts_per_column() -> None:
    calls = next(s for s in S.SPECS if s.target == "research.search_calls")
    row = dict.fromkeys(calls.source_columns)
    row.update(id="3", ts=60, cache_hit=1, kind="search", provider="web")
    (out,) = calls.payload([row])
    got = dict(zip(calls.target_columns, out, strict=True))
    assert got["id"] == 3 and got["cache_hit"] is True
    assert got["ts"] == dt.datetime(1970, 1, 1, 0, 1, tzinfo=dt.UTC)


def test_keep_ids_is_full_mode_only() -> None:
    chunks = next(s for s in S.SPECS if s.target == "research.chunks")
    assert chunks.keep_ids([(1, 10, 0, "a"), (2, 10, 1, "b")]) == [1, 2]
    with pytest.raises(ValueError, match="full-mode"):
        next(s for s in S.SPECS if s.mode == "watermark").keep_ids([])


def test_docs_reconcile_runs_before_chunks() -> None:
    """The docs delete cascades to chunks; the chunks pass after it re-establishes the survivors."""
    order = [s.target for s in S.SPECS]
    assert order.index("research.docs") < order.index("research.chunks")
    assert all(s.watermark_col is None for s in S.SPECS if s.mode == "full")
    assert all(s.watermark_col for s in S.SPECS if s.mode == "watermark")


def _ledger(path: Path, ids: list[int]) -> None:
    calls = next(s for s in S.SPECS if s.target == "research.search_calls")
    # UNTYPED columns on purpose: no affinity converts a TEXT bind, so this pins `_bind` (a watermark
    # bound as '3' would sort above every INTEGER id and read nothing).
    with closing(sqlite3.connect(path)) as c, c:
        c.execute(f"CREATE TABLE search_calls ({', '.join(calls.source_columns)})")
        for i in ids:
            c.execute("INSERT INTO search_calls (id, ts, kind, provider) VALUES (?, ?, 'search', 'x')", (i, i))


def test_read_rows_pages_past_the_watermark_in_order(tmp_path: Path) -> None:
    calls = next(s for s in S.SPECS if s.target == "research.search_calls")
    path = tmp_path / calls.sqlite_file
    _ledger(path, [5, 1, 4580, 999, 3])
    assert [r["id"] for r in src.read_rows(path, calls, None, 2)] == [5, 1, 4580, 999, 3]  # first run: all
    assert [r["id"] for r in src.read_rows(path, calls, "3", 2)] == [5, 999]  # numeric order
    assert src.read_rows(path, calls, "4580", 10) == []


def test_source_path_is_the_spec_file_under_the_data_dir(tmp_path: Path) -> None:
    calls = next(s for s in S.SPECS if s.target == "research.search_calls")
    assert src.source_path(str(tmp_path), calls) == tmp_path / "ledger.db"
