"""The search ledger: a row for every metered call, never the query text, and a /metrics view that
refuses to turn a dark ledger into zeros."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from content_data.research.repositories.ledger_repo import LedgerRepo


@pytest.fixture
def led(tmp_path):
    return LedgerRepo(str(tmp_path / "ledger.db"))


def _rows(led):
    with closing(sqlite3.connect(led.path)) as c, c:
        return c.execute(
            "SELECT kind, provider, lane, query_hash, url_host, n_results, cache_hit, error "
            "FROM search_calls ORDER BY id"
        ).fetchall()


def test_records_each_kind(led):
    led.write("search", "searxng", lane="news", query="acme earnings", n_results=5)
    led.write("fetch", "crawl4ai", url="https://www.sec.gov/x", nbytes=200_000)
    led.write("quote", "yahoo", lane="XYZ", cache_hit=True)
    assert [r[0] for r in _rows(led)] == ["search", "fetch", "quote"]


def test_THE_QUERY_IS_NOT_STORED(led):
    """Checked against the FILE BYTES, not the schema: an unused column is not a guarantee."""
    led.write("search", "searxng", query="a very distinctive private question")
    assert b"a very distinctive private question" not in Path(led.path).read_bytes()
    assert _rows(led)[0][3] is not None, "a hash should still be recorded"


def test_the_same_query_hashes_the_same_way(led):
    led.write("search", "searxng", query="same")
    led.write("search", "searxng", query="same")
    h = [r[3] for r in _rows(led)]
    assert h[0] == h[1]


def test_a_url_keeps_only_its_HOST(led):
    led.write("fetch", "urllib", url="https://example.com/deep/path?secret=1")
    assert _rows(led)[0][4] == "example.com"
    assert b"secret=1" not in Path(led.path).read_bytes()


def test_failures_are_recorded_not_dropped(led):
    led.write("search", "searxng", query="q", n_results=0, error=RuntimeError("boom"))
    assert _rows(led)[0][7] == "boom"


def test_a_broken_ledger_never_raises(tmp_path):
    """Fail-open: a directory cannot be opened as a database."""
    LedgerRepo(str(tmp_path)).write("search", "searxng", query="q")


def test_expired_rows_are_pruned_on_the_scheduled_write(tmp_path):
    led = LedgerRepo(str(tmp_path / "l.db"), prune_every=2)
    led.write("search", "searxng", query="old")
    with closing(sqlite3.connect(led.path)) as c, c:
        c.execute("UPDATE search_calls SET ts = ts - ?", (led.retention_days * 86400 + 3600,))
    led.write("search", "searxng", query="new")  # the 2nd write prunes
    assert len(_rows(led)) == 1, "the expired row should be gone, the fresh one kept"


def test_rows_inside_the_window_survive_the_prune(tmp_path):
    led = LedgerRepo(str(tmp_path / "l.db"), prune_every=2)
    led.write("search", "searxng", query="recent")
    led.write("search", "searxng", query="new")
    assert len(_rows(led)) == 2


def test_a_dark_ledger_emits_up_0_AND_NO_COUNTERS(tmp_path):
    text = LedgerRepo(str(tmp_path)).metrics()
    assert "research_ledger_up 0" in text
    assert "research_calls_total{" not in text
    assert "research_call_errors_total{" not in text


def test_counters_are_per_kind_and_provider(led):
    led.write("search", "searxng", query="q", n_results=5, latency_ms=1200)
    led.write("search", "searxng", query="q2", n_results=3, latency_ms=800)
    led.write("fetch", "crawl4ai", url="https://x.com/a", nbytes=4096, latency_ms=100)
    text = led.metrics()
    assert "research_ledger_up 1" in text
    assert 'research_calls_total{kind="search",provider="searxng"} 2' in text
    assert 'research_calls_total{kind="fetch",provider="crawl4ai"} 1' in text
    assert 'research_results_total{kind="search",provider="searxng"} 8' in text
    assert 'research_latency_ms_sum{kind="search",provider="searxng"} 2000' in text
    assert 'research_latency_ms_count{kind="search",provider="searxng"} 2' in text
    # A fetch never MEASURES n_results: its series is omitted, never a measured-looking 0.
    assert 'research_results_total{kind="fetch"' not in text
    assert 'research_response_bytes_total{kind="search"' not in text
    assert 'research_response_bytes_total{kind="fetch",provider="crawl4ai"} 4096' in text


def test_errors_and_cache_hits_are_separate_series(led):
    led.write("fetch", "cache", url="https://x.com/a", cache_hit=True)
    led.write("fetch", "urllib", url="https://x.com/b", error=RuntimeError("403"))
    text = led.metrics()
    assert 'research_cache_hits_total{kind="fetch",provider="cache"} 1' in text
    assert 'research_call_errors_total{kind="fetch",provider="urllib"} 1' in text
    assert 'research_call_errors_total{kind="fetch",provider="cache"} 0' in text


def test_empty_ledger_omits_the_freshness_gauge_rather_than_zeroing_it(led):
    led.metrics()
    text = led.metrics()
    assert "research_ledger_up 1" in text
    assert "research_ledger_newest_call_timestamp_seconds" not in text.split("# TYPE research_ledger_newest")[1]


def test_no_query_hash_or_host_is_exposed(led):
    led.write(
        "fetch", "urllib", url="https://very-distinctive-host.example/x", query="a very distinctive private question"
    )
    text = led.metrics()
    assert "very-distinctive-host" not in text
    assert "distinctive" not in text


def test_label_values_are_escaped(led):
    led.write("fetch", 'we"ird\\one', url="https://x.com/a")
    assert r'provider="we\"ird\\one"' in led.metrics()


def test_every_help_has_a_type(led):
    led.write("search", "searxng", query="q")
    lines = led.metrics().splitlines()
    assert {ln.split()[2] for ln in lines if ln.startswith("# HELP")} == {
        ln.split()[2] for ln in lines if ln.startswith("# TYPE")
    }
