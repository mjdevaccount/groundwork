"""usecases/evidence_spans: a leaf, pure functions over injected fetch, rerank and clock."""

from __future__ import annotations

import datetime
import unittest

from content_data.research.usecases import evidence_spans as evidence


class TestEvidenceSpans(unittest.TestCase):
    """evidence.py is a leaf: pure functions over injected fetch/rerank."""

    def test_split_respects_the_span_cap(self):
        text = ("word " * 400) + "\n\n" + "Short para."
        spans = evidence.split_spans(text, 700)
        assert spans
        assert all(len(s) <= 700 for s in spans)

    def test_one_page_cannot_fill_every_slot(self):
        hits = [
            {"title": "a", "url": "https://a.example/", "snippet": "", "published": "", "flag": ""},
            {"title": "b", "url": "https://b.example/", "snippet": "b fact", "published": "", "flag": ""},
        ]
        page = "\n\n".join(f"para {i} fact" for i in range(30))
        spans, _ = evidence.build_spans(
            "fact",
            hits,
            lambda u: page if "a." in u else None,
            lambda q, d: [0.9] * len(d),
            k=6,
            fetch_top=2,
            span_chars=40,
        )
        per = {}
        for s in spans:
            per[s["url"]] = per.get(s["url"], 0) + 1
        assert per["https://a.example/"] <= evidence.MAX_SPANS_PER_URL
        assert per.get("https://b.example/", 0) >= 1

    def test_a_slow_page_is_left_behind_not_waited_for(self):
        import threading

        gate = threading.Event()
        hits = [
            {"title": "slow", "url": "https://slow.example/", "snippet": "slow fed", "published": "", "flag": ""},
            {"title": "fast", "url": "https://fast.example/", "snippet": "fast fed", "published": "", "flag": ""},
        ]

        def fetch(u):
            if "slow" in u:
                gate.wait(5)
                return "late page about fed"
            return "fast page about fed"

        spans, st = evidence.build_spans("fed", hits, fetch, lambda q, d: [0.5] * len(d), fetch_timeout=0.3)
        gate.set()
        assert st["n_fetched"] == 1
        assert any(s["url"] == "https://slow.example/" for s in spans)  # snippet survives
        assert "late page about fed" not in {s["text"] for s in spans}

    def test_a_short_rerank_reply_degrades_to_lexical(self):
        hits = [{"title": "t", "url": "https://a.example/", "snippet": "fed held", "published": "", "flag": ""}]
        spans, st = evidence.build_spans("fed", hits, lambda u: None, lambda q, d: [], k=3)
        assert st["ranked"] == "lexical"
        assert len(spans) == 1

    def test_url_date_reads_the_path_never_the_host(self):
        assert evidence.url_date("https://x.com/markets/2026/09/24/fed-holds") == "2026-09-24"
        assert evidence.url_date("https://x.com/news/fed-2026-09-24-rates") == "2026-09-24"
        assert evidence.url_date("https://x.com/a/20260924/b") == "2026-09-24"
        assert evidence.url_date("https://20260924.example/fed") is None
        assert evidence.url_date("https://x.com/2026/02/31/nope") is None  # no such day
        assert evidence.url_date("https://x.com/story/12026092415") is None  # digit run
        assert evidence.url_date("") is None

    def test_span_says_where_its_date_came_from(self):
        hits = [
            {"title": "e", "url": "https://a.example/x", "snippet": "fed e", "published": "2026-09-23", "flag": ""},
            {"title": "u", "url": "https://b.example/2026/09/22/y", "snippet": "fed u", "published": "", "flag": ""},
            {"title": "n", "url": "https://c.example/z", "snippet": "fed n", "published": "", "flag": ""},
        ]
        spans, _ = evidence.build_spans("fed", hits, lambda u: None, lambda q, d: [0.5] * len(d), fetch_top=0)
        got = {s["title"]: (s["published"], s["published_src"]) for s in spans}
        assert got == {"e": ("2026-09-23", "engine"), "u": ("2026-09-22", "url"), "n": (None, None)}

    def test_recency_drops_old_dated_hits_keeps_undated(self):
        hits = [
            {"url": "https://a/x", "published": "2026-09-25"},
            {"url": "https://b/2024/01/02/old", "published": ""},
            {"url": "https://c/x", "published": ""},
        ]
        kept, dropped = evidence.within_recency(
            hits, 7, datetime.datetime.now(datetime.UTC).date(), asof=datetime.date(2026, 9, 27)
        )
        assert [h["url"] for h in kept] == ["https://a/x", "https://c/x"]
        assert dropped == 1
        assert evidence.within_recency(hits, None, datetime.datetime.now(datetime.UTC).date())[1] == 0

    def test_without_asof_the_injected_today_ends_the_window(self):
        # The caller's clock, not the host's: a UTC host is a day ahead of a US-session evening.
        hits = [{"url": "https://a/x", "published": "2026-09-25"}, {"url": "https://b/x", "published": "2026-09-10"}]
        kept, dropped = evidence.within_recency(hits, 7, datetime.date(2026, 9, 27))
        assert ([h["url"] for h in kept], dropped) == (["https://a/x"], 1)

    def test_replay_asof_drops_hits_dated_after_it(self):
        # A replay of 09-22 searched on 09-28: this week's stories must not take the top-k.
        hits = [
            {"url": "https://a/x", "published": "2026-09-25"},
            {"url": "https://b/x", "published": "2026-09-22"},
            {"url": "https://c/x", "published": "2026-09-10"},
            {"url": "https://d/x", "published": ""},
        ]
        kept, dropped = evidence.within_recency(
            hits, 7, datetime.datetime.now(datetime.UTC).date(), asof=datetime.date(2026, 9, 22)
        )
        assert [h["url"] for h in kept] == ["https://b/x", "https://d/x"]
        assert dropped == 2
        kept, _ = evidence.within_recency(
            hits, None, datetime.datetime.now(datetime.UTC).date(), asof=datetime.date(2026, 9, 22)
        )
        assert [h["url"] for h in kept] == ["https://b/x", "https://c/x", "https://d/x"]
