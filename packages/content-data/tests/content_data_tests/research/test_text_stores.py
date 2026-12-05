"""The memory, knowledge and signals-FTS stores and the FTS MATCH builder."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from content_data.research.domain.text import fts_query, item_codes_line, query_terms, signal_day
from content_data.research.repositories import signals_fts_repo
from content_data.research.repositories.knowledge_repo import KnowledgeRepo
from content_data.research.repositories.memory_repo import MemoryRepo
from content_data.research.repositories.signals_fts_repo import SignalsFtsRepo, floor_iso
from content_data.research.repositories.stores import StorePaths

#: The source table the signals shadow reads (a signal store's `events`, the columns it selects).
SIGNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_url TEXT, event_class TEXT,
    headline TEXT, body TEXT, tickers TEXT, item_codes TEXT, published_at TEXT,
    fetched_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new'
);
"""


def test_short_tickers_lead_and_survive_the_token_cap():
    q = fts_query(
        "what are the outlooks and the forecasts for F and GM heading into the earnings "
        "season with analysts expecting margins pressure tariffs inventory"
    )
    assert q.startswith('"F" OR "GM"')
    assert q.count(" OR ") == 13  # 14 tokens


def test_an_operator_word_is_a_quoted_phrase():
    assert '"OR"' in fts_query("OR earnings") and "OR OR" not in fts_query("OR earnings")


def test_dotted_abbreviations_donate_no_junk_tokens():
    assert '"U"' not in fts_query("U.S. tariffs")


def test_query_terms_dedupe_case_insensitively_and_drop_bare_numbers():
    assert query_terms("GM gm Ford ford 2026 EPS") == ["GM", "Ford", "EPS"]


def test_item_codes_and_days():
    assert item_codes_line(["5.02", "9.99"]).startswith("8-K items: 5.02 (Departure")
    assert item_codes_line([]) == ""
    assert signal_day("Tue, 02 Dec 2026 14:00:00 GMT", None) == "2026-12-02"
    assert signal_day("2026-12-01T10:00:00", None) == "2026-12-01"
    assert signal_day("", "2026-11-30T00:00:00") == "2026-11-30"


def test_store_paths_keep_the_data_dir_names():
    """research-sync, the backup and the verify contract read these exact names under /data."""
    p = StorePaths.under("/data")
    assert (p.memory, p.knowledge, p.ledger, p.fetch_cache, p.signals, p.signals_fts) == (
        "/data/memory.db",
        "/data/knowledge.db",
        "/data/ledger.db",
        "/data/fetch_cache.db",
        "/data/signal.db",
        "/data/signals-fts.db",
    )


def test_memory_stores_dedups_and_recalls(tmp_path):
    m = MemoryRepo(str(tmp_path / "memory.db"))
    answer = "ACME reported revenue of $35.1B, see https://example.com/acme " + "x" * 200
    m.store("quick-think", "What did ACME report?", answer, fetched=["https://sec.gov/a"])
    m.store("quick-think", "what did  acme report?", answer + " newer")  # same question key
    rows = m.recent()
    assert len(rows) == 1 and rows[0]["answer"].endswith("newer")
    m.store("quick-think", "What did ACME report?", answer, fetched=["https://sec.gov/a"])
    assert m.recent()[0]["sources"][:2] == ["https://sec.gov/a", "https://example.com/acme"]
    assert m.candidates("ACME revenue")[0][1] == "What did ACME report?"
    assert m.recent(q="12345")  # an empty MATCH lists recent rows instead of []


def test_memory_dedup_replaces_on_the_collapsed_key_both_sides(tmp_path):
    """A stored question with a double space dedups against its single-spaced twin: the key is
    applied to the COLUMN too (upstream lowercased the column only, so these never deduped)."""
    m = MemoryRepo(str(tmp_path / "memory.db"))
    answer = "x" * 250
    m.store("m", "What  did ACME   report?", answer)
    m.store("m", "what did acme report?", answer + " 2")
    m.store("m", "WHAT DID ACME REPORT?", answer + " 3")
    with closing(sqlite3.connect(tmp_path / "memory.db")) as c, c:
        assert c.execute("SELECT COUNT(*) FROM research").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM research_fts WHERE research_fts = '\"acme\"'").fetchone()[0] == 1


def test_memory_refuses_short_or_failed_answers(tmp_path):
    m = MemoryRepo(str(tmp_path / "memory.db"))
    m.store("m", "q", "too short")
    m.store("m", "q", "(error) " + "x" * 300)
    assert m.recent() == []


def test_knowledge_ingest_upserts_and_skips_placeholders(tmp_path):
    k = KnowledgeRepo(str(tmp_path / "knowledge.db"))
    chunk = lambda text: [text[i : i + 100] for i in range(0, len(text), 100)]  # noqa: E731
    doc = {"url": "https://t.e/golden", "title": "Golden Triangle", "content": "golden triangle entry " * 20}
    assert k.ingest(doc, chunk) == ("added", 5)
    assert k.ingest(doc, chunk) == ("unchanged", 0)
    assert k.ingest({**doc, "content": "golden triangle exit " * 10}, chunk)[0] == "updated"
    soon = {"url": "https://t.e/x", "title": "Coming Soon: flows", "content": "y" * 900}
    assert k.ingest(soon, chunk) == ("unchanged", 0)
    assert k.ingest({"url": "", "content": "z" * 100}, chunk) == ("error", 0)
    assert k.count() == 1 and k.stats()["chunks"] == 3
    assert k.candidates("golden triangle exit")[0][1] == "https://t.e/golden"


def test_an_unreadable_knowledge_store_is_unknown_not_empty(tmp_path):
    k = KnowledgeRepo(str(tmp_path))  # a directory: sqlite cannot open it
    assert k.count() is None
    assert k.stats() == {"up": False}


def _signal_db(path, rows):
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript(SIGNAL_SCHEMA)
        c.executemany(
            "INSERT INTO events(event_id, source, source_url, event_class, headline, body, tickers, "
            "item_codes, published_at, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            rows,
        )


def test_signals_shadow_mirrors_clean_rows_only_and_searches(tmp_path):
    now = floor_iso(0)
    _signal_db(
        tmp_path / "signal.db",
        [
            ("a", "yahoo_rss", "https://y/a", "news", "Acme beats", "body", '["ACME"]', "[]", "", now),
            ("b", "edgar_8k", "https://s/b", "filing", "Globex 8-K", "ceo departs", '["GLBX"]', '["5.02"]', "", now),
            ("c", "stocktwits", "https://t/c", "social", "Acme moon", "", '["ACME"]', "[]", "", now),
        ],
    )
    s = SignalsFtsRepo(str(tmp_path / "signals-fts.db"), str(tmp_path / "signal.db"))
    assert s.recent_count() == 2  # stocktwits excluded by design
    assert [r[0] for r in s.candidates("Acme")] == ["Acme beats"]
    assert [r[0] for r in s.candidates("", ticker="GLBX", event_class="filing")] == ["Globex 8-K"]
    assert s.candidates("Acme", event_class="filing") == []


def test_signals_shadow_pages_across_a_shared_timestamp(tmp_path, monkeypatch):
    """A page boundary inside one fetched_at second must not skip that second's remaining rows."""
    monkeypatch.setattr(signals_fts_repo, "PAGE", 2)
    now = floor_iso(0)
    _signal_db(
        tmp_path / "signal.db",
        [(f"e{i}", "yahoo_rss", f"https://y/{i}", "news", f"Headline {i}", "", "[]", "[]", "", now) for i in range(5)],
    )
    s = SignalsFtsRepo(str(tmp_path / "signals-fts.db"), str(tmp_path / "signal.db"))
    s.sync(force=True)
    assert s.recent_count() == 5
    _signal_db(tmp_path / "signal.db", [("e5", "edgar_8k", "https://s/5", "filing", "Late", "", "[]", "[]", "", now)])
    s.sync(force=True)
    assert s.recent_count() == 6


def test_signals_shadow_never_writes_the_source(tmp_path):
    _signal_db(tmp_path / "signal.db", [])
    before = (tmp_path / "signal.db").read_bytes()
    SignalsFtsRepo(str(tmp_path / "s.db"), str(tmp_path / "signal.db")).sync(force=True)
    assert (tmp_path / "signal.db").read_bytes() == before


def test_a_store_whose_setup_fails_closes_its_handle(tmp_path, monkeypatch):
    """open_store: a setup that raises must not leave an open database behind."""
    import pytest

    from content_data.research.repositories import stores

    opened: list[sqlite3.Connection] = []
    real = sqlite3.connect

    def _recording_connect(*a, **k):
        conn = real(*a, **k)
        opened.append(conn)
        return conn

    def _boom(_conn):
        raise sqlite3.OperationalError("schema refused")

    monkeypatch.setattr(stores.sqlite3, "connect", _recording_connect)
    with pytest.raises(sqlite3.OperationalError):
        stores.open_store(str(tmp_path / "x.db"), 1, _boom)
    [conn] = opened
    with pytest.raises(sqlite3.ProgrammingError):  # closed: any use refuses
        conn.execute("SELECT 1")
