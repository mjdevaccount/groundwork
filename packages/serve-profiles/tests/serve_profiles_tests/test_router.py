"""The router presets check: what the pinned router lists, held to the profile."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

import pytest

from serve_profiles import router
from serve_profiles.fetch import FetchError
from serve_profiles.smoke import SmokeFailed

from ._fakes import FakeUpstream, profile

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

LISTED = {
    "qwen3.5-9b": {"qwen3.5"},
    "qwen3.6-27b": set(),
    "embeddings": {"qwen3-embedding"},
    "embeddings-4b": {"qwen3-embedding-4b"},
    "reranker": {"bge-reranker"},
    "reranker-qwen": {"qwen3-reranker"},
}


def _body(models: dict[str, set[str]]) -> dict[str, object]:
    return {"data": [{"id": k, "aliases": sorted(v), "object": "model"} for k, v in models.items()]}


def test_listed_reads_the_model_list() -> None:
    body = {"data": [{"id": "a", "aliases": ["x", 3]}, {"id": "b"}, {"id": 7}, "junk"]}
    assert router.listed(body) == {"a": {"x"}, "b": set()}


@pytest.mark.parametrize("body", [[], {"data": {}}, {"models": []}])
def test_listed_refuses_what_is_not_a_model_list(body: object) -> None:
    with pytest.raises(ValueError, match="not a model list"):
        router.listed(body)


def test_findings() -> None:
    assert router.findings(profile(), LISTED) == []
    short = {k: v for k, v in LISTED.items() if k != "reranker"} | {"qwen3.5-9b": set()}
    assert router.findings(profile(), short) == [
        "the router lists model qwen3.5-9b without its aliases ['qwen3.5']",
        "the router does not list model reranker (it lists ['embeddings', 'embeddings-4b', 'qwen3.5-9b',"
        " 'qwen3.6-27b', 'reranker-qwen'])",
    ]


def _fake_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object) -> list[list[str]]:
    """The build fetch and the server replaced: `serving` yields a base URL, `get_json` answers."""
    seen: list[list[str]] = []
    monkeypatch.setattr(router, "fetch_unpacked", lambda up, repo, tag, asset, cache: tmp_path)
    monkeypatch.setattr(router, "find_program", lambda root, name: root / name)

    @contextlib.contextmanager
    def serving(argv: list[str], port: int, log: Path, *, ready: str, ready_s: float) -> Iterator[str]:
        seen.append(argv)
        assert ready == "/models"
        if isinstance(answer, SmokeFailed):
            log.write_text("error: invalid argument: --no-such-option\n", encoding="utf-8")
            raise answer
        yield "http://127.0.0.1:1"

    def get_json(url: str, timeout: float) -> object:
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(router, "serving", serving)
    monkeypatch.setattr(router, "get_json", get_json)
    return seen


def test_check_starts_the_router_on_the_presets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ini = tmp_path / "presets.ini"
    ini.write_text("version = 1\n", encoding="utf-8")
    seen = _fake_build(tmp_path, monkeypatch, _body(LISTED))
    assert router.check(profile(), FakeUpstream(), tmp_path, "ubuntu-x64", ini) == []
    assert seen[0][1:3] == ["--models-preset", str(ini)]


@pytest.mark.parametrize(
    ("answer", "want"),
    [
        (SmokeFailed("the server exited with code 1 before it was ready"), "--no-such-option"),
        (OSError("HTTP 500"), "HTTP 500"),
        ({"error": "x"}, "not a model list"),
        (_body({}), "does not list model qwen3.5-9b"),
    ],
)
def test_check_findings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object, want: str) -> None:
    ini = tmp_path / "presets.ini"
    ini.write_text("version = 1\n", encoding="utf-8")
    _fake_build(tmp_path, monkeypatch, answer)
    got = router.check(profile(), FakeUpstream(), tmp_path, "win-x64", ini)
    assert any(want in g for g in got), got


def test_check_could_not_look(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="no presets file"):
        router.check(profile(), FakeUpstream(), tmp_path, "win-x64", tmp_path / "absent.ini")
    (tmp_path / "p.ini").write_text("version = 1\n", encoding="utf-8")
    with pytest.raises(FetchError, match="no release"):
        router.check(profile(), FakeUpstream(), tmp_path, "win-x64", tmp_path / "p.ini")
