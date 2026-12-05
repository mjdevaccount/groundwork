"""Knowledge.search (rerank, relevance floor, budget) and readiness (llama hard, search hop for the beat)."""

from __future__ import annotations

from typing import Any

from content_data.research.repositories.knowledge_repo import KnowledgeRepo
from content_data.research.usecases.knowledge import MIN_SCORE, Knowledge
from content_data.research.usecases.readiness import Upstreams, readiness, search_hop_up

UP = Upstreams("http://llama/v1/", "http://searx/search", "http://c4/md")


def _kn(tmp_path, scores: list[float] | None) -> Knowledge:
    repo = KnowledgeRepo(str(tmp_path / "k.db"))

    def rerank(query: str, docs: list[str], timeout_s: float) -> list[float]:
        if scores is None:
            raise RuntimeError("down")
        return scores[: len(docs)]

    kn = Knowledge(repo, rerank)
    kn.ingest(
        [
            {"url": f"https://k.example/{i}", "title": f"T{i}", "content": f"Kelly sizing note {i}. " * 30}
            for i in range(6)
        ]
    )
    return kn


def test_below_the_floor_is_empty_so_the_model_falls_back_to_the_web(tmp_path):
    assert _kn(tmp_path, [MIN_SCORE / 2] * 24).search("Kelly sizing") == ""


def test_reranked_hits_are_source_tagged(tmp_path):
    out = _kn(tmp_path, [0.9] * 24).search("Kelly sizing")
    assert out.startswith("SOURCE: https://k.example/")
    assert "(reference knowledge, ingested " in out


def test_a_rerank_failure_fails_open_to_bm25(tmp_path):
    assert _kn(tmp_path, None).search("Kelly sizing").startswith("SOURCE: ")


def test_no_match_is_empty(tmp_path):
    assert _kn(tmp_path, [0.9] * 24).search("zzzqqq") == ""


def test_ingest_caps_and_counts(tmp_path):
    kn = Knowledge(KnowledgeRepo(str(tmp_path / "k.db")), lambda q, d, t: [])
    out = kn.ingest([{"url": "", "content": "x"}, {"url": "https://a", "content": "body text. " * 20}])
    assert (out["error"], out["added"], out["stats"]["docs"]) == (1, 1, 1)


def _probe(state: dict[str, dict[str, Any]]):
    seen: list[str] = []

    def probe(url: str) -> dict[str, Any]:
        seen.append(url)
        return next(v for k, v in state.items() if url.startswith(k))

    return probe, seen


def test_readiness_is_llama_only_and_probes_all_three():
    probe, seen = _probe(
        {
            "http://llama": {"up": False, "error": "ConnectError"},
            "http://searx": {"up": True, "status": 302},
            "http://c4": {"up": True, "status": 405},
        }
    )
    ok, deps = readiness(probe, UP)
    assert (ok, seen) == (False, ["http://llama/v1/models", "http://searx", "http://c4/md"])
    assert deps["searx"]["status"] == 302


def test_the_search_hop_ignores_llama_and_treats_5xx_as_down():
    probe, seen = _probe({"http://searx": {"up": True, "status": 302}})
    assert search_hop_up(probe, UP) is True and seen == ["http://searx"]
    assert search_hop_up(lambda u: {"up": True, "status": 503}, UP) is False
    assert search_hop_up(lambda u: {"up": False, "error": "x"}, UP) is False
