"""Evidence.run -- search -> fetch -> rerank -> dated spans, no model; one evidence ledger row."""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from contextlib import closing
from typing import Any

import pytest

from content_data.research.repositories.fetch_cache_repo import FetchCacheRepo
from content_data.research.repositories.ledger_repo import LedgerRepo
from content_data.research.usecases.evidence import Evidence, budget_rerank
from content_data.research.usecases.fetch import Fetcher

TODAY = dt.datetime.now(dt.UTC).date().isoformat()
HITS = [
    {
        "title": "Fed holds",
        "url": "https://news.example/fed",
        "snippet": "The Fed held rates.",
        "published": TODAY,
        "flag": "",
    },
    {
        "title": "Paywalled",
        "url": "https://wsj.com/x",
        "snippet": "WSJ says the Fed held.",
        "published": "",
        "flag": "paywalled",
    },
]
PAGE = (
    "The Federal Reserve held rates steady on Wednesday.\n\n"
    + "Powell said inflation remains elevated. " * 3
    + "\n\nUnrelated footer text."
)


class FakeSearch:
    def __init__(self, hits: list[dict] | None, error: str = "") -> None:
        self._hits, self.error = hits, error
        self.calls: list[tuple] = []
        self.today = lambda: dt.datetime.now(dt.UTC).date()

    def hits(
        self, query: str, recency: str | None = None, category: str | None = None, caller: str | None = None, **_: Any
    ) -> tuple[list[dict] | None, dict]:
        self.calls.append((recency, category))
        if self._hits is None:
            return None, {"error": self.error}
        return [dict(h) for h in self._hits], {"recency_dropped": False}


class Renderer:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def fetch(self, url: str) -> str | None:
        self.urls.append(url)
        return PAGE * 3


class Plain:
    def fetch_text(self, url: str) -> str:
        raise AssertionError("renderer answers first")


def held(query: str, docs: list[str], timeout_s: float) -> list[float]:
    return [0.9 if "held" in d else 0.1 for d in docs]


@pytest.fixture
def make(tmp_path):
    ledger = LedgerRepo(str(tmp_path / "l.db"))
    renderer = Renderer()

    def build(hits=HITS, error="", rerank=held, internal=lambda h: False):
        search = FakeSearch(hits, error)
        fetcher = Fetcher(renderer, Plain(), FetchCacheRepo(str(tmp_path / "fc.db")), ledger, rerank, internal)
        return Evidence(search, fetcher, rerank, ledger), search

    def rows() -> list[tuple]:
        with closing(sqlite3.connect(ledger.path)) as c:
            return c.execute("SELECT kind, caller, latency_ms, error FROM search_calls ORDER BY id").fetchall()

    build.rows, build.renderer = rows, renderer
    return build


def test_evidence_shape(make):
    ev, search = make()
    code, out = ev.run("fed held rates", k=4, caller="day_brief")
    assert code == 200
    assert {"query", "spans", "n_search", "n_fetched", "latency_ms"} <= set(out)
    assert (out["n_search"], out["n_fetched"], out["ranked"]) == (2, 1, "rerank")
    assert make.renderer.urls == ["https://news.example/fed"]  # the paywalled hit never fetched
    assert 1 <= len(out["spans"]) <= 4
    for s in out["spans"]:
        assert set(s) == {"id", "url", "title", "published", "published_src", "fetched_at", "text", "score", "kind"}
        assert len(s["text"]) <= 700
    assert out["spans"][0]["published"] == TODAY
    assert search.calls == [(None, "news")]  # news lane WITHOUT time_range
    assert out["n_dated"] == sum(1 for s in out["spans"] if s["published"])
    rows = make.rows()
    assert ("fetch", "day_brief") in [(r[0], r[1]) for r in rows]
    [evrow] = [r for r in rows if r[0] == "evidence"]
    assert evrow[1] == "day_brief" and evrow[2] is not None


def test_evidence_rerank_fail_open(make):
    def down(query: str, docs: list[str], timeout_s: float) -> list[float]:
        raise RuntimeError("reranker down")

    ev, _ = make(rerank=down)
    code, out = ev.run("fed held rates")
    assert (code, out["ranked"]) == (200, "lexical")
    assert out["spans"]
    assert all(0.0 <= s["score"] <= 1.0 for s in out["spans"])


def test_evidence_upstream_failure_is_502_and_ledgered(make):
    ev, _ = make(hits=None, error="search failed: boom")
    code, _ = ev.run("q", caller="day_brief")
    assert code == 502
    [evrow] = [r for r in make.rows() if r[0] == "evidence"]
    assert evrow[1] == "day_brief" and "boom" in evrow[3]


def test_evidence_ssrf_blocked(make):
    meta = [
        {
            "title": "meta",
            "url": "http://192.0.2.254/latest/meta-data",
            "snippet": "held",
            "published": "",
            "flag": "",
        }
    ]
    ev, _ = make(hits=meta, internal=lambda h: h == "192.0.2.254")
    code, out = ev.run("held")
    assert (code, out["n_fetched"]) == (200, 0)
    assert make.renderer.urls == []
    assert {s["kind"] for s in out["spans"]} == {"snippet"}


def test_evidence_asof_replays_a_past_day(make):
    ev, _ = make()
    code, out = ev.run("fed held rates", asof=dt.datetime.now(dt.UTC).date() - dt.timedelta(days=1))
    assert (code, out["n_stale"], out["n_search"]) == (200, 1, 1)
    assert not any(s["published"] for s in out["spans"])


def test_budget_rerank_hands_the_port_what_is_left_and_refuses_when_spent():
    seen: list[float] = []

    def port(query: str, docs: list[str], timeout_s: float) -> list[float]:
        seen.append(timeout_s)
        return [0.0] * len(docs)

    budget_rerank(port, time.time(), budget_s=24.0)("q", ["a"])
    assert 23.0 < seen[0] <= 24.0
    with pytest.raises(TimeoutError):
        budget_rerank(port, time.time() - 23.5, budget_s=24.0)("q", ["a"])
