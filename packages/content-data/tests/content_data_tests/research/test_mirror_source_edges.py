"""The mirror's SQLite read at its edges: identifiers it refuses, and a watermark bound the way the
source compares it (int, float, or ISO text) -- a mis-typed bind reads nothing, silently."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from content_data.research.domain import mirror_specs as S
from content_data.research.repositories import mirror_source_repo as src


def test_a_non_plain_identifier_is_refused_never_quoted() -> None:
    with pytest.raises(ValueError, match="plain SQLite identifier"):
        src._q('ts"; DROP TABLE x; --')


def test_watermarks_bind_as_the_source_compares_them() -> None:
    assert src._bind("42") == 42
    assert src._bind("1.5") == 1.5
    assert src._bind("2026-12-03T01:00:00Z") == "2026-12-03T01:00:00Z"


def test_an_iso_watermark_pages_events_by_text(tmp_path: Path) -> None:
    events = next(s for s in S.SPECS if s.target == "research.events")
    path = tmp_path / events.sqlite_file
    with closing(sqlite3.connect(path)) as c, c:
        c.execute(f"CREATE TABLE events ({', '.join(events.source_columns)})")
        for h in (1, 2, 3):
            c.execute("INSERT INTO events (event_id, fetched_at) VALUES (?, ?)", (f"e{h}", f"2026-12-03T0{h}:00:00Z"))
    rows = src.read_rows(path, events, "2026-12-03T01:00:00Z", 10)
    assert [r["event_id"] for r in rows] == ["e2", "e3"]
    assert events.advance(rows, "2026-12-03T01:00:00Z") == "2026-12-03T03:00:00Z"


def test_advance_skips_a_null_watermark_value() -> None:
    answers = next(s for s in S.SPECS if s.target == "research.answers")
    assert answers.advance([{"id": None}, {"id": 7}], None) == "7"
    assert answers.advance([{"id": None}], "3") == "3"


def test_as_bool_keeps_unknown_unknown() -> None:
    assert S.as_bool(None) is None
    assert S.as_bool(0) is False
