"""Search.hits -- lanes, recency, order, dedup, ledger -- against a recording SearchProvider fake
and an injected rerank + ledger. A recency=day discussion search once returned a years-old forum
thread, and a forum's hot/top order was reshuffled by the text-match rerank -- both pinned here.
What the provider puts on the wire is the provider adapter's own test.
"""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from structlog.testing import capture_logs

from content_data.research.usecases import search as search_mod
from content_data.research.usecases.search import ORDERED_SNIPPET_MAX, Search, unresponsive_names


def _day(offset: int) -> str:
    return (datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=offset)).isoformat()


ROWS = [
    {
        "title": "fresh A",
        "url": "https://a.example/1",
        "content": "a",
        "engine": "reddit",
        "publishedDate": _day(0) + "T01:00:00",
    },
    {"title": "undated B", "url": "https://b.example/2", "content": "b", "engine": "reddit"},
    {
        "title": "dead 2018",
        "url": "https://c.example/3",
        "content": "c",
        "engine": "level1techs",
        "publishedDate": "2018-12-18T00:00:00",
    },
    {
        "title": "fresh D",
        "url": "https://d.example/4",
        "content": "d",
        "engine": "reddit",
        "publishedDate": _day(0) + "T09:00:00",
    },
]

CONFIG: dict[str, Any] = {
    "categories": ["general", "news", "social media"],
    "engines": [{"name": "hackernews", "categories": ["it"]}, {"name": "lemmy posts", "categories": ["social media"]}],
}


class Ledger:
    def __init__(self) -> None:
        self.rows: list[tuple[tuple, dict]] = []

    def write(self, *args: Any, **kw: Any) -> None:
        self.rows.append((args, kw))


class Provider:
    """A SearchProvider fake: records what it was asked, answers `body` (None = the provider fails)."""

    def __init__(self, body: dict | None) -> None:
        self.body = body
        self.config_down = False
        self.calls: list[dict[str, Any]] = []
        self.registry_reads = 0

    def search(
        self, query: str, *, recency: str | None = None, category: str | None = None, engines: list[str] | None = None
    ) -> dict[str, Any]:
        self.calls.append({"query": query, "recency": recency, "category": category, "engines": engines})
        if self.body is None:
            raise RuntimeError("provider answered 502")
        return self.body

    def registry(self, now: float | None = None) -> tuple[frozenset[str], frozenset[str]] | None:
        self.registry_reads += 1
        if self.config_down:
            return None
        return (frozenset(CONFIG["categories"]), frozenset(e["name"] for e in CONFIG["engines"]))


PARKED = {"reddit": "parked: refused by the source", "reddit search": "parked: refused by the source"}
TODAY = lambda: datetime.datetime.now(datetime.UTC).date()  # noqa: E731


class World:
    """A fake provider + a counting rerank that scores the LAST input highest."""

    def __init__(self, body: dict | None = None) -> None:
        self.provider = Provider(body if body is not None else {"results": [dict(r) for r in ROWS]})
        self.reranked = 0
        self.ledger = Ledger()
        self.search = Search(self.provider, self._rerank, self.ledger, today=TODAY, parked=PARKED)

    def _rerank(self, query: str, docs: list[str], timeout_s: float) -> list[float]:
        self.reranked += 1
        return [(i + 1) / len(docs) for i in range(len(docs))]

    def searches(self) -> list[dict[str, Any]]:
        return self.provider.calls


def titles(hits: list[dict]) -> list[str]:
    return [h["title"] for h in hits]


class TestOrder:
    def test_a_row_dated_before_the_window_is_dropped_and_counted(self):
        hits, meta = World().search.hits("q", recency="day", category="news")
        assert "dead 2018" not in titles(hits)
        assert meta["n_stale"] == 1
        assert "undated B" in titles(hits)  # undated cannot be judged, so it stays

    def test_without_recency_nothing_is_dropped(self):
        hits, meta = World().search.hits("q", category="news")
        assert len(hits) == 4
        assert meta["n_stale"] == 0

    def test_relevance_is_the_default_and_runs_the_rerank(self):
        w = World()
        hits, meta = w.search.hits("q", category="news")
        assert (w.reranked, meta["rank"]) == (1, "relevance")
        assert titles(hits)[0] == "fresh D"
        assert meta["ranked_scores"] == sorted(meta["ranked_scores"], reverse=True)

    def test_source_keeps_the_engines_order_and_skips_the_rerank(self):
        w = World()
        hits, _ = w.search.hits("q", category="news", rank="source")
        assert w.reranked == 0
        assert titles(hits) == ["fresh A", "undated B", "dead 2018", "fresh D"]

    def test_newest_orders_by_date_with_undated_last(self):
        w = World()
        hits, _ = w.search.hits("q", category="news", rank="newest")
        assert w.reranked == 0
        assert titles(hits) == ["fresh D", "fresh A", "dead 2018", "undated B"]

    def test_published_is_the_day_and_published_at_keeps_the_hour(self):
        hits, _ = World().search.hits("q", category="news", rank="newest")
        assert hits is not None
        by = {h["title"]: h for h in hits}
        assert by["fresh D"]["published"] == _day(0)
        assert by["fresh D"]["published_at"] == _day(0) + "T09:00:00"
        assert by["undated B"]["published_at"] == ""

    def test_ordered_rows_keep_their_text_and_relevance_keeps_the_teaser(self):
        w = World(
            {"results": [{"title": "t", "url": "https://r.example/1", "content": "x" * 2000, "engine": "reddit"}]}
        )
        hits, _ = w.search.hits("q", category="news", rank="source")
        assert hits is not None
        assert len(hits[0]["snippet"]) == ORDERED_SNIPPET_MAX
        hits, _ = w.search.hits("q", category="news")
        assert hits is not None
        assert len(hits[0]["snippet"]) == 240

    def test_an_unknown_rank_falls_back_to_relevance(self):
        _, meta = World().search.hits("q", category="news", rank="spicy")
        assert meta["rank"] == "relevance"

    def test_a_rerank_failure_keeps_the_engine_order(self):
        w = World()

        def boom(query: str, docs: list[str], timeout_s: float) -> list[float]:
            raise TimeoutError("reranker busy")

        w.search.rerank = boom
        hits, meta = w.search.hits("q", category="news")
        assert titles(hits) == ["fresh A", "undated B", "dead 2018", "fresh D"]
        assert meta["ranked_scores"] == []

    def test_canonical_duplicates_take_one_slot(self):
        rows = [
            {"title": "one", "url": "https://x.example/a?utm_source=t", "content": "1"},
            {"title": "two", "url": "https://x.example/a", "content": "2"},
        ]
        hits, _ = World({"results": rows}).search.hits("q", category="news", rank="source")
        assert titles(hits) == ["one"]


class TestZeroAndLedger:
    def test_a_zero_names_who_did_not_answer_in_its_log_and_ledgers_one_row(self):
        w = World({"results": [], "unresponsive_engines": [["bing news rss", "rss_search.FeedEmpty"]]})
        with capture_logs() as logs:
            hits, meta = w.search.hits("federal reserve", category="news", rank="source", caller="t")
        assert (hits, meta["n_results"]) == ([], 0)
        assert meta["unresponsive"] == ["bing news rss"]
        [line] = [e for e in logs if e["event"] == "research_search"]
        assert line["unresponsive"] == ["bing news rss"]
        [(args, kw)] = w.ledger.rows
        assert (args, kw["n_results"], kw["caller"], kw["lane"]) == (("search", "searxng"), 0, "t", "news")

    def test_a_hit_ledgers_its_engines_and_logs_no_unresponsive(self):
        w = World()
        with capture_logs() as logs:
            w.search.hits("q", category="news", rank="source")
        [line] = [e for e in logs if e["event"] == "research_search"]
        assert (line["n_results"], line["n_dated"], line["unresponsive"]) == (4, 3, None)
        [(_, kw)] = w.ledger.rows
        assert kw["engines"] == "reddit,level1techs"

    def test_zero_under_a_time_filter_retries_once_unfiltered(self):
        w = World()

        def flaky(query: str, *, recency: str | None = None, **kw: Any) -> dict[str, Any]:
            w.provider.calls.append({"recency": recency})
            return {"results": []} if recency else {"results": [dict(ROWS[0])]}

        w.provider.search = flaky  # type: ignore[method-assign]
        hits, meta = w.search.hits("q", recency="week", category="news")
        assert [c["recency"] for c in w.provider.calls] == ["week", None]
        assert meta["recency_dropped"] is True
        assert titles(hits) == ["fresh A"]

    def test_a_provider_failure_is_ledgered_and_reported(self):
        w = World()
        w.provider.body = None
        hits, meta = w.search.hits("q", category="news")
        assert hits is None
        assert meta["error"].startswith("search failed:")
        [(_, kw)] = w.ledger.rows
        assert kw["error"] is not None


class TestLanesThroughSearch:
    """The resolver as hits() uses it: what SearXNG receives, and what is never sent."""

    def test_registry_category_reaches_searxng(self):
        w = World()
        hits, _ = w.search.hits("fed rates", category="social media")
        assert len(hits) == 4
        assert w.searches()[0]["category"] == "social media"

    def test_explicit_engines_reach_searxng(self):
        w = World()
        w.search.hits("vacuum", engines=["hackernews", "lemmy posts"])
        assert w.searches()[0]["engines"] == ["hackernews", "lemmy posts"]

    def test_unknown_category_never_reaches_searxng(self):
        w = World()
        hits, meta = w.search.hits("fed rates", category="nosuchcat")
        assert hits is None
        assert meta["bad_request"] is True
        assert w.searches() == []

    def test_a_parked_engine_is_refused_ledgered_and_never_sent(self):
        w = World()
        hits, meta = w.search.hits("r/homelab", engines=["reddit", "reddit search"], caller="t")
        assert hits is None
        assert meta["bad_request"] is True
        assert "refused by the source" in meta["error"]
        assert w.searches() == []
        [(args, kw)] = w.ledger.rows
        assert (args, kw["lane"], kw["caller"]) == (("search", "searxng"), "refused", "t")
        assert "refused by the source" in kw["error"]

    def test_builtin_lane_does_not_read_the_registry(self):
        w = World()
        w.search.hits("fed rates", category="news")
        assert w.provider.registry_reads == 0

    def test_registry_down_still_serves_builtin_lanes(self):
        w = World()
        w.provider.config_down = True
        hits, _ = w.search.hits("fed rates", category="news")
        assert len(hits) == 4
        hits, meta = w.search.hits("fed rates", category="social media")
        assert hits is None
        assert "could not be read" in meta["error"]


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (None, []),
        ([["b", "x"], ["a", "y"], ["b", "z"]], ["a", "b"]),
        (["bare"], ["bare"]),
    ],
)
def test_unresponsive_names(raw, want):
    assert unresponsive_names(raw) == want


def test_module_constants_hold_their_contract():
    assert search_mod.RELEVANCE_HITS < search_mod.RERANK_INPUT <= search_mod.MAX_ORDERED_HITS
    assert set(search_mod.RECENCY_DAYS) == set(search_mod.RECENCIES)
