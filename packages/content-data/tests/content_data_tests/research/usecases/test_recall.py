"""recall: prior research (MemoryRecall) and the archived-signals tool (SignalsSearch).

The rerank floor, the age decay and the one-per-question dedup are pinned here. DELIBERATE: a
rerank failure recalls NOTHING (an unranked prior is the dangerous kind), never bm25 order.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from content_data.research.usecases import recall as R
from content_data.research.usecases.recall import MemoryRecall, SignalsSearch, decayed


class Memory:
    def __init__(self, rows: list[tuple[int, str, str]]) -> None:
        self.rows = rows
        self.stored: list[tuple[Any, ...]] = []

    def candidates(self, question: str) -> list[tuple[int, str, str]]:
        return self.rows

    def store(self, *args: Any) -> None:
        self.stored.append(args)


class Signals:
    def __init__(self, rows: list[tuple[Any, ...]], recent: int | None = 100) -> None:
        self.rows = rows
        self.recent = recent

    def recent_count(self, days: float = 7) -> int | None:
        return self.recent

    def candidates(self, query: Any, ticker: Any = None, event_class: Any = None, since_days: int = 7):
        return self.rows


def scores(*s: float):
    return lambda q, docs, timeout_s: list(s)


def boom(q: str, docs: list[str], timeout_s: float) -> list[float]:
    raise TimeoutError("rerank down")


def test_decayed_halves_every_half_life_and_never_grows():
    assert decayed(1.0, R.HALF_LIFE_D) == pytest.approx(0.5)
    assert decayed(0.8, -3) == 0.8


class TestMemoryRecall:
    def test_the_floor_the_decay_and_the_dedup(self):
        now = int(time.time())
        rows = [
            (now - 3600, "What did the Fed do?", "held"),  # fresh, relevant
            (now - 86400 * 30, "fed decision", "old"),  # relevant but a month old
            (now - 60, "what  did the FED do?", "dup"),  # same question key as row 0
            (now, "lunch menu", "noise"),
        ]  # under the floor
        got = MemoryRecall(Memory(rows), scores(0.9, 0.95, 0.85, 0.1)).recall("fed")
        assert [a for _, _, a in got] == ["held", "old"]
        assert got[0][0] == "1h"

    def test_no_candidates_or_a_failed_rerank_recalls_nothing(self):
        assert MemoryRecall(Memory([]), scores()).recall("q") == []
        assert MemoryRecall(Memory([(1, "q", "a")]), boom).recall("q") == []

    def test_at_most_recall_n(self):
        now = int(time.time())
        rows = [(now, f"question {i}", f"a{i}") for i in range(R.MEMORY_RECALL_N + 2)]
        got = MemoryRecall(Memory(rows), scores(*[0.9] * len(rows))).recall("q")
        assert len(got) == R.MEMORY_RECALL_N

    def test_store_passes_through(self):
        mem = Memory([])
        MemoryRecall(mem, scores()).store("m", "q", "a", ["https://x"])
        assert mem.stored == [("m", "q", "a", ["https://x"])]


def _event(i: int, klass: str = "news") -> tuple[Any, ...]:
    return (
        f"headline {i}",
        f"body {i}",
        f"https://e{i}.example",
        klass,
        "[]",
        "2026-12-03T14:00:00Z",
        "2026-12-03T14:05:00Z",
    )


class TestSignalsSearch:
    def test_ready_needs_enough_recent_events(self):
        assert SignalsSearch(Signals([], R.SIGNALS_MIN_RECENT), scores()).ready()
        assert not SignalsSearch(Signals([], R.SIGNALS_MIN_RECENT - 1), scores()).ready()
        assert not SignalsSearch(Signals([], None), scores()).ready()

    def test_reranked_over_the_threshold_and_tagged_by_class(self):
        rows = [_event(i, "filing" if i == 4 else "news") for i in range(R.SIGNALS_RERANK_OVER + 1)]
        out = SignalsSearch(Signals(rows), scores(0.1, 0.2, 0.3, 0.4, 0.9)).search("q")
        assert out.startswith("SOURCE: https://e4.example (filing, published")
        assert out.index("headline 3") < out.index("headline 0")

    def test_a_failed_rerank_keeps_bm25_order(self):
        rows = [_event(i) for i in range(R.SIGNALS_RERANK_OVER + 1)]
        out = SignalsSearch(Signals(rows), boom).search("q")
        assert out.index("headline 0") < out.index("headline 4")

    def test_nothing_matching_is_empty_and_the_budget_holds(self):
        assert SignalsSearch(Signals([]), scores()).search("q") == ""
        rows = [_event(i) for i in range(3)]
        out = SignalsSearch(Signals(rows), scores()).search("q", budget=10)
        assert out.count("SOURCE:") == 1  # the first entry always lands
