"""The research mirror end to end: real SQLite stores -> a real Postgres (a fresh database per test)
through `run_once`. No stand-ins on either side."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest

from content_data import observe
from content_data.research.domain.mirror_specs import SPECS
from content_data.research.repositories import mirror_repo
from content_data.research.usecases.sync_mirror import CycleResult, run_once
from content_data_tests._fakes import RecordingSink
from content_data_tests.research._pg import scratch_database


@pytest.fixture
def mirror_dsn() -> Iterator[str]:
    with scratch_database() as dsn:
        yield dsn


@contextmanager
def _db(path: Path) -> Iterator[sqlite3.Connection]:
    """Commit AND close: `with sqlite3.connect()` only commits, and an open handle pins the file."""
    c = sqlite3.connect(path)
    try:
        with c:
            yield c
    finally:
        c.close()


def _create(data: Path, table_spec: str, rows: list[dict[str, Any]]) -> None:
    spec = next(s for s in SPECS if s.target == table_spec)
    with _db(data / spec.sqlite_file) as c:
        c.execute(f"CREATE TABLE IF NOT EXISTS {spec.source_table} ({', '.join(spec.source_columns)})")
        for r in rows:
            marks = ", ".join("?" * len(r))
            c.execute(f"INSERT INTO {spec.source_table} ({', '.join(r)}) VALUES ({marks})", tuple(r.values()))


def _seed(data: Path) -> None:
    _create(
        data,
        "research.answers",
        [
            {"id": i, "ts": 1_700_000_000 + i, "model": "m", "question": f"q{i}", "answer": "a", "sources": "not json"}
            for i in (1, 2, 999, 4580)
        ],
    )
    _create(data, "research.docs", [{"id": 1, "url": "u1", "chunk_count": 2}, {"id": 2, "url": "u2", "chunk_count": 1}])
    _create(
        data,
        "research.chunks",
        [
            {"id": 10, "doc_id": 1, "seq": 0, "text": "a"},
            {"id": 11, "doc_id": 1, "seq": 1, "text": "b"},
            {"id": 20, "doc_id": 2, "seq": 0, "text": "c"},
        ],
    )
    _create(
        data,
        "research.events",
        [
            {
                "event_id": f"e{i}",
                "source": "rss",
                "headline": "h",
                "tickers": '["AAA"]',
                "fetched_at": f"2026-12-03T0{i}:00:00Z",
                "status": "new",
            }
            for i in (1, 2)
        ],
    )
    _create(
        data,
        "research.search_calls",
        [{"id": i, "ts": 1_700_000_000, "kind": "search", "provider": "web", "cache_hit": 0} for i in (1, 2, 3)],
    )
    _create(data, "research.score_log", [])


def _q(dsn: str, stmt: LiteralString) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn) as c:
        return c.execute(stmt).fetchall()


def _sync(dsn: str, data: Path, batch: int = 5000) -> CycleResult:
    with psycopg.connect(dsn, autocommit=False) as c:
        mirror_repo.ensure_schema(c)
        return run_once(c, str(data), batch)


def test_first_cycle_copies_every_store_and_records_state(mirror_dsn: str, tmp_path: Path) -> None:
    _seed(tmp_path)
    res = _sync(mirror_dsn, tmp_path)
    assert not res.failed
    assert res.copied == {
        "research.answers": 4,
        "research.docs": 2,
        "research.chunks": 3,
        "research.events": 2,
        "research.search_calls": 3,
    }
    state = dict(_q(mirror_dsn, "SELECT table_name, watermark FROM research.sync_state"))
    assert state["research.answers"] == "4580"  # numeric max, not '999'
    assert state["research.events"] == "2026-12-03T02:00:00Z"
    assert len(state) == len(SPECS)  # score_log is empty but still recorded
    assert _q(mirror_dsn, "SELECT sources FROM research.answers WHERE id = 1") == [(["not json"],)]


def test_the_schema_reapplies_cleanly(mirror_dsn: str) -> None:
    with psycopg.connect(mirror_dsn) as c:
        mirror_repo.ensure_schema(c)
        mirror_repo.ensure_schema(c)  # every process boot re-runs it


def test_a_small_batch_pages_the_delta(mirror_dsn: str, tmp_path: Path) -> None:
    _seed(tmp_path)
    assert _sync(mirror_dsn, tmp_path, batch=2).copied["research.answers"] == 4  # first run reads all
    _create(tmp_path, "research.answers", [{"id": i, "ts": 1} for i in (5000, 5001, 5002)])
    assert _sync(mirror_dsn, tmp_path, batch=2).copied["research.answers"] == 2
    assert _sync(mirror_dsn, tmp_path, batch=2).copied["research.answers"] == 1


def test_second_cycle_costs_the_delta_and_reconciles_the_corpus(mirror_dsn: str, tmp_path: Path) -> None:
    _seed(tmp_path)
    _sync(mirror_dsn, tmp_path)
    _create(
        tmp_path, "research.search_calls", [{"id": 4, "ts": 1, "kind": "fetch", "provider": "cache", "cache_hit": 1}]
    )
    with _db(tmp_path / "knowledge.db") as c:  # a re-ingest emits FEWER chunks
        c.execute("DELETE FROM chunks WHERE id = 11")
        c.execute("DELETE FROM docs WHERE id = 2")
        c.execute("DELETE FROM chunks WHERE doc_id = 2")
    res = _sync(mirror_dsn, tmp_path)
    assert res.copied["research.search_calls"] == 1 and "research.answers" not in res.copied
    assert _q(mirror_dsn, "SELECT id FROM research.chunks ORDER BY id") == [(10,)]
    assert _q(mirror_dsn, "SELECT id FROM research.docs") == [(1,)]
    assert _q(mirror_dsn, "SELECT rows_synced FROM research.sync_state WHERE table_name = 'research.search_calls'") == [
        (4,)
    ]


def test_an_emptied_or_missing_store_never_wipes_the_mirror(mirror_dsn: str, tmp_path: Path) -> None:
    _seed(tmp_path)
    _sync(mirror_dsn, tmp_path)
    (tmp_path / "knowledge.db").unlink()  # the mount broke
    res = _sync(mirror_dsn, tmp_path)
    assert _q(mirror_dsn, "SELECT count(*) FROM research.chunks") == [(3,)]
    # ...and says so: a missing store is a FAILED table, never a quiet 0-row copy
    assert sorted(res.failed) == ["research.chunks", "research.docs"]
    (err,) = _q(mirror_dsn, "SELECT last_error FROM research.sync_state WHERE table_name = 'research.docs'")
    assert err[0] and "research store missing" in err[0]
    _create(tmp_path, "research.docs", [])  # an empty file where the corpus was
    _create(tmp_path, "research.chunks", [])
    _sync(mirror_dsn, tmp_path)
    assert _q(mirror_dsn, "SELECT count(*) FROM research.docs") == [(2,)]


def test_a_failing_table_is_recorded_reported_and_the_rest_still_copy(mirror_dsn: str, tmp_path: Path) -> None:
    _seed(tmp_path)
    (tmp_path / "ledger.db").unlink()
    with _db(tmp_path / "ledger.db") as c:  # a store whose schema drifted
        c.execute("CREATE TABLE search_calls (id)")
        c.execute("INSERT INTO search_calls VALUES (1)")
    sink = RecordingSink()
    prev = observe.install(sink)
    try:
        res = _sync(mirror_dsn, tmp_path)
    finally:
        observe.install(prev)
    assert list(res.failed) == ["research.search_calls"]
    assert res.copied["research.answers"] == 4 and res.copied["research.events"] == 2
    (err,) = _q(mirror_dsn, "SELECT last_error FROM research.sync_state WHERE table_name = 'research.search_calls'")
    assert err[0] and "no such column" in err[0]
    # the host's unit of work hears it too, not only the mirror's own bookkeeping
    assert sink.attrs["degraded"] is True
    assert sink.attrs["degraded_reasons"][0].startswith("research_mirror: research.search_calls failed")


def test_reconcile_refuses_an_empty_keep_list(mirror_dsn: str) -> None:
    docs = next(s for s in SPECS if s.target == "research.docs")
    with psycopg.connect(mirror_dsn) as c:
        mirror_repo.ensure_schema(c)
        with c.cursor() as cur, pytest.raises(ValueError, match="nothing to keep"):
            mirror_repo.reconcile(cur, docs, [])
