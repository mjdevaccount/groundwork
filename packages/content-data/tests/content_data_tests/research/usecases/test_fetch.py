"""Fetcher -- refusal policy (every refusal a ledger row), two cache tiers, two fetch tiers, rerank.

The ledger and the cross-request cache are the REAL SQLite stores under tmp_path; the network
tiers are fakes.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from content_data.research.domain.chunking import FETCH_BUDGET, FETCH_WHOLE_UNDER
from content_data.research.domain.policy import BLOCKED_FETCH_DOMAINS
from content_data.research.repositories.fetch_cache_repo import FetchCacheRepo
from content_data.research.repositories.ledger_repo import LedgerRepo
from content_data.research.usecases.fetch import FAILED, Fetcher, refusal_reason

PAGE = "real article text. " * 40


class Renderer:
    def __init__(self, body: str | None = PAGE) -> None:
        self.body = body
        self.urls: list[str] = []

    def fetch(self, url: str) -> str | None:
        self.urls.append(url)
        return self.body


class Plain:
    def __init__(self, body: str = PAGE, exc: Exception | None = None) -> None:
        self.body, self.exc = body, exc
        self.urls: list[str] = []

    def fetch_text(self, url: str) -> str:
        self.urls.append(url)
        if self.exc:
            raise self.exc
        return self.body


def _rerank(query: str, docs: list[str], timeout_s: float) -> list[float]:
    return [1.0 if "needle" in d else 0.0 for d in docs]


@pytest.fixture
def world(tmp_path):
    class W:
        ledger = LedgerRepo(str(tmp_path / "ledger.db"))
        cache = FetchCacheRepo(str(tmp_path / "fc.db"))
        renderer = Renderer()
        plain = Plain()

        def fetcher(self, **kw) -> Fetcher:
            return Fetcher(
                kw.get("renderer", self.renderer),
                kw.get("plain", self.plain),
                self.cache,
                self.ledger,
                kw.get("rerank", _rerank),
                lambda host: host == "192.0.2.254",
            )  # no DNS in a unit test

        def rows(self) -> list[tuple]:
            with closing(sqlite3.connect(self.ledger.path)) as c:
                if not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'search_calls'").fetchone():
                    return []  # the schema is lazy: nothing written, no rows
                return c.execute(
                    "SELECT kind, provider, lane, url_host, caller, error, cache_hit FROM search_calls ORDER BY id"
                ).fetchall()

    return W()


class TestRefusalIsCounted:
    def test_a_measured_blocker_is_refused_and_counted(self, world):
        f = world.fetcher()
        for url, host in (
            ("https://stockanalysis.com/stocks/mir/", "stockanalysis.com"),
            ("https://www.stocktitan.net/news/x.html", "www.stocktitan.net"),
        ):
            why = f.refusal(url, caller="loop_enrich")
            assert why and why.startswith("blocked: ")
            assert world.rows()[-1][:6] == ("fetch", "refused", "blocked_domain", host, "loop_enrich", None)

    def test_each_rule_is_its_own_lane(self, world):
        f = world.fetcher()
        f.refusal("https://www.wsj.com/a")
        f.refusal("http://192.0.2.254/latest/meta-data")
        f.refusal("ftp://example.com/x")
        assert [r[2] for r in world.rows()] == ["paywalled", "internal", "invalid"]
        assert all(r[1] == "refused" and r[5] is None for r in world.rows())

    def test_a_host_that_sometimes_works_is_not_refused(self, world):
        f = world.fetcher()
        for url in ("https://www.benzinga.com/news/1", "https://www.sec.gov/Archives/x"):
            assert f.refusal(url) is None
        assert world.rows() == []

    def test_refusals_reach_metrics_without_reading_as_errors(self, world):
        world.fetcher().refusal("https://stockanalysis.com/etf/")
        text = world.ledger.metrics()
        assert 'research_calls_total{kind="fetch",provider="refused"} 1' in text
        assert 'research_call_errors_total{kind="fetch",provider="refused"} 0' in text

    def test_page_never_reaches_the_network_for_a_blocked_host(self, world):
        out = world.fetcher().page("https://stockanalysis.com/etf/", caller="loop")
        assert out.startswith("blocked: ")
        assert world.renderer.urls == world.plain.urls == []

    def test_every_declared_block_says_why(self):
        for d, why in BLOCKED_FETCH_DOMAINS.items():
            assert why.strip() and d.split(".")[0] in why

    def test_the_reason_is_pure_apart_from_the_dns_guard(self):
        assert refusal_reason("https://example.com/x", lambda h: False) is None
        why = refusal_reason("https://example.com/x", lambda h: True)
        assert why is not None and why[0] == "internal"


class TestTiers:
    def test_renderer_first_then_cross_request_cache(self, world):
        f = world.fetcher()
        assert f.text("https://x.example/a", caller="c") == (PAGE, "crawl4ai")
        assert f.text("https://x.example/a", caller="c") == (PAGE, "cache_xreq")
        assert world.renderer.urls == ["https://x.example/a"]
        assert [(r[1], r[6]) for r in world.rows()] == [("crawl4ai", 0), ("cache_xreq", 1)]

    def test_the_request_dict_is_the_first_tier(self, world):
        f, cache = world.fetcher(), {}
        f.text("https://x.example/a", cache=cache)
        assert f.text("https://x.example/a", cache=cache)[1] == "cache"

    def test_a_thin_render_falls_back_to_the_plain_tier(self, world):
        f = world.fetcher(renderer=Renderer(None))
        assert f.text("https://x.example/b")[1] == "urllib"

    def test_both_tiers_failing_is_one_ledgered_error_and_nothing_cached(self, world):
        f = world.fetcher(renderer=Renderer(None), plain=Plain(exc=OSError("reset")))
        text, source = f.text("https://x.example/c")
        assert (text.startswith(FAILED), source) == (True, "fail")
        assert world.rows()[-1][5].startswith(FAILED)
        assert world.cache.get("https://x.example/c") is None

    def test_evidence_text_is_none_for_refused_and_failed(self, world):
        assert world.fetcher().evidence_text("https://www.wsj.com/a") is None
        bad = world.fetcher(renderer=Renderer(None), plain=Plain(exc=OSError("x")))
        assert bad.evidence_text("https://x.example/d") is None
        assert world.fetcher().evidence_text("https://x.example/e") == PAGE


class TestPage:
    def test_a_short_page_is_returned_whole_with_its_source(self, world):
        out = world.fetcher(renderer=Renderer("# Title here\n" + PAGE)).page("https://x.example/s", query="q")
        assert out.startswith("SOURCE: https://x.example/s\nTITLE: Title here\n")
        assert len(PAGE) < FETCH_WHOLE_UNDER

    def test_a_long_page_returns_the_relevant_chunk_from_deep_inside(self, world):
        long = ("filler paragraph text. " * 60 + "\n\n") * 20 + "the needle is here.\n\n" + "tail. " * 50
        out = world.fetcher(renderer=Renderer(long)).page("https://x.example/l", query="needle")
        assert "the needle is here." in out
        assert len(out) <= FETCH_BUDGET + 200

    def test_a_rerank_failure_fails_open_to_the_head(self, world):
        def down(query: str, docs: list[str], timeout_s: float) -> list[float]:
            raise RuntimeError("reranker down")

        long = "para text here. " * 2000
        out = world.fetcher(renderer=Renderer(long), rerank=down).page("https://x.example/f", query="x")
        assert out.startswith("SOURCE: ")
        assert len(out) <= FETCH_BUDGET + 200

    def test_no_query_returns_the_head(self, world):
        long = "para text here. " * 2000
        out = world.fetcher(renderer=Renderer(long)).page("https://x.example/h")
        assert out.endswith(long[:FETCH_BUDGET])
