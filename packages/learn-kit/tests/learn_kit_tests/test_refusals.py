"""The refusal paths of the registries and the extra guard: a bad request is a result, never a raise."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from learn_kit._extras import extra
from learn_kit.registry import JsonlModelRegistry, MemoryModelRegistry

if TYPE_CHECKING:
    from pathlib import Path


def registries(tmp_path: Path) -> list[Any]:
    return [MemoryModelRegistry(), JsonlModelRegistry(tmp_path / "models.jsonl")]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"name": ""}, "empty model name"),
        ({"tags": {"k": 1}}, "tags must map str to str"),
        ({"artifact_uri": ""}, "artifact_uri must be"),
        ({"run_ref": 3}, "run_ref must be"),
        ({"model": {"m": object()}}, "model not JSON-able"),
    ],
)
async def test_a_bad_registration_is_a_request_fault(tmp_path: Path, kwargs: dict[str, Any], reason: str) -> None:
    for reg in registries(tmp_path):
        args: dict[str, Any] = {"name": "m", "model": {"w": 1}} | kwargs
        got = await reg.register(args.pop("name"), **args)
        assert (got.written, got.outcome) == (0, "request_fault") and reason in (got.reason or ""), got


async def test_a_bad_version_or_alias_is_a_request_fault(tmp_path: Path) -> None:
    for reg in registries(tmp_path):
        assert (await reg.register("m", model={"w": 1})).ok
        assert (await reg.set_alias("m", "live", True)).outcome == "request_fault"  # a bool is no version
        assert (await reg.set_alias("m", "", 1)).reason == "empty alias"
        assert (await reg.get("m", "1")).outcome == "request_fault"
        assert (await reg.get("m", 1)).version is not None
        assert (await reg.set_alias("m", "live", 1)).ok
        read = await reg.by_alias("m", "live")
        assert read.ok and read.version is not None and read.version.version == 1


async def test_an_unreadable_log_is_unavailable_everywhere(tmp_path: Path) -> None:
    reg = JsonlModelRegistry(tmp_path)  # a directory: neither readable as a log nor appendable
    assert (await reg.register("m", model={})).outcome == "unavailable"
    assert (await reg.set_alias("m", "live", 1)).outcome == "unavailable"
    assert (await reg.by_alias("m", "live")).outcome == "unavailable"
    assert (await reg.get("m", 1)).outcome == "unavailable"


async def test_a_failed_append_is_unavailable(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("", encoding="utf-8")
    reg = JsonlModelRegistry(tmp_path / "file" / "models.jsonl")  # its parent is a file
    assert (await reg.register("m", model={})).outcome == "unavailable"


async def test_a_failed_alias_append_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg = JsonlModelRegistry(tmp_path / "models.jsonl")
    assert (await reg.register("m", model={})).ok
    monkeypatch.setattr(reg, "_append", lambda event: "disk full")
    assert (await reg.set_alias("m", "live", 1)).reason == "disk full"


def test_a_missing_module_names_the_extra() -> None:
    with pytest.raises(ModuleNotFoundError, match=r"learn-kit\[sklearn\]") as caught, extra("sklearn"):
        import a_module_no_one_installs  # type: ignore[import-not-found]  # noqa: F401
    assert caught.value.name == "a_module_no_one_installs"
    # learn-kit is not on PyPI and the name is unclaimed there: the hint must carry the git
    # source, or a user following it installs whoever registers `learn-kit` on PyPI.
    assert "@ git+https://github.com/mjdevaccount/groundwork#subdirectory=packages/learn-kit" in str(caught.value)
