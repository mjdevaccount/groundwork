"""search_text: web_search as the model reads it -- (undated) marks, flags, the relevance-gated auto-read."""

from __future__ import annotations

from typing import Any

from content_data.research.usecases.search_text import (
    ENRICH_MIN_SCORE,
    SearchText,
    enrich_target,
    format_hits,
)


def hit(i: int, *, published: str = "2026-12-03", flag: str = "", url: str | None = None) -> dict[str, Any]:
    return {
        "title": f"t{i}",
        "url": f"https://h{i}.example" if url is None else url,
        "snippet": f"s{i}",
        "published": published,
        "flag": flag,
    }


class TestFormat:
    def test_dated_undated_and_flagged(self):
        out = format_hits([hit(0), hit(1, published=""), hit(2, flag="paywalled")])
        assert "- t0 (published 2026-12-03)\n  url: https://h0.example\n  s0" in out
        assert "- t1 (undated)" in out
        assert "[paywalled - snippet only, do NOT fetch_page this url]" in out


class TestEnrichTarget:
    HI, LO = ENRICH_MIN_SCORE + 0.1, ENRICH_MIN_SCORE - 0.1

    def test_the_first_fetchable_hit_when_its_own_score_clears(self):
        assert enrich_target([hit(0, flag="unfetchable"), hit(1)], [self.HI, self.HI]) == "https://h1.example"

    def test_falling_through_to_a_hit_under_the_floor_reads_nothing(self):
        assert enrich_target([hit(0, url=""), hit(1)], [self.HI, self.LO]) == ""

    def test_a_weak_top_score_or_no_scores_reads_nothing(self):
        assert enrich_target([hit(0)], [self.LO]) == ""
        assert enrich_target([hit(0)], []) == ""


class Search:
    def __init__(self, hits: list[dict] | None, meta: dict[str, Any]) -> None:
        self.result = (hits, meta)
        self.calls: list[tuple[Any, ...]] = []

    def hits(self, query: str, recency: Any = None, category: Any = None, caller: Any = None):
        self.calls.append((query, recency, category, caller))
        return self.result


class Fetcher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def page(self, url: str, **kw: Any) -> str:
        self.calls.append((url, kw))
        return "PAGE BODY"


class TestSearchText:
    def test_an_error_and_no_results_are_said_plainly(self):
        assert SearchText(Search(None, {"error": "search failed: 502"}), Fetcher()).run("q") == "search failed: 502"
        assert SearchText(Search([], {}), Fetcher()).run("q") == "no results"

    def test_enrich_auto_reads_the_target_with_the_query_as_focus(self):
        search, fetcher = Search([hit(0), hit(1)], {"ranked_scores": [0.9, 0.8]}), Fetcher()
        cache: dict[str, str] = {}
        out = SearchText(search, fetcher, caller="loop").run("fed", "week", "news", enrich=True, cache=cache)
        assert search.calls == [("fed", "week", "news", "loop")]
        assert out.endswith("PAGE BODY") and "AUTO-READ PAGE (https://h0.example)" in out
        assert fetcher.calls == [
            ("https://h0.example", {"focus": "fed", "query": "fed", "cache": cache, "caller": "loop_enrich"})
        ]

    def test_without_enrich_nothing_is_fetched(self):
        fetcher = Fetcher()
        out = SearchText(Search([hit(0)], {"ranked_scores": [0.9]}), fetcher).run("q")
        assert "AUTO-READ" not in out and fetcher.calls == []
