"""The rerank meter: every call counted by outcome, failures re-raised for the usecase's fallback."""

from __future__ import annotations

import pytest

from content_data.research.usecases.rerank_meter import MeteredRerank


def _ok(query: str, docs: list[str], timeout_s: float) -> list[float]:
    return [1.0] * len(docs)


def _down(query: str, docs: list[str], timeout_s: float) -> list[float]:
    raise TimeoutError("rerank timed out")


def test_counts_ok_and_failed_and_reraises():
    m = MeteredRerank(_ok)
    assert m("q", ["a", "b"], 1.0) == [1.0, 1.0]
    down = MeteredRerank(_down)
    with pytest.raises(TimeoutError):
        down("q", ["a"], 1.0)
    assert 'research_rerank_calls_total{outcome="ok"} 1' in m.metrics()
    assert 'research_rerank_calls_total{outcome="failed"} 0' in m.metrics()
    assert 'research_rerank_calls_total{outcome="failed"} 1' in down.metrics()


def test_both_outcomes_are_present_before_any_call():
    """Zero here IS measured (no call has failed since start), unlike the ledger's NULL series."""
    text = MeteredRerank(_ok).metrics()
    assert "# TYPE research_rerank_calls_total counter" in text
    assert text.count("research_rerank_calls_total{") == 2
