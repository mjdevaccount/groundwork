"""A source kind and a prompt-pack root arrive by the PACK path (a `platform_kit.packs` report, held
by `content_data.contract.check`) into the same `Plugins` the built-ins fill, under the same checks
and the same duplicate refusal; a registry loaded by the pack path equals the one loaded from
built-ins; and nothing is discovered (no `content_data` entry-point group is read)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from content_data.registry import loader, plugins
from content_data.registry.loader import ContentRegistryError
from content_data.registry.plugins import PROMPT_PACKS, SOURCE_KIND, ContentPluginError, PromptPacks, SourceKind
from content_data_tests.synthetic import domain
from content_data_tests.synthetic.report import Report, report


def _meter(name: str = "meter") -> SourceKind:
    return SourceKind(name, domain.MeterAttributes, transport="api", normalize=domain.normalize_meter)


def test_a_kind_and_a_root_by_the_pack_path_land_attributed_to_their_pack(tmp_path: Path) -> None:
    got = plugins.discover(
        pack_report=report({(SOURCE_KIND, "meter"): _meter(), (PROMPT_PACKS, "house"): PromptPacks("house", tmp_path)}),
    )
    assert got.kinds["meter"].plugin == "house-pack"
    assert tmp_path.resolve() in got.pack_roots
    assert got.names == (plugins.CORE,)


def test_the_pack_path_loads_the_same_registry_as_the_builtins() -> None:
    """The parity proof: the house domain's `meter` kind as a built-in and as a pack contribution
    loads the same specs."""
    by_hook = domain.load()
    by_pack = loader.load(
        domain.CONTENT_YAML,
        base=domain.HouseSource,
        spec=domain.HouseSpec,
        pack_report=report({(SOURCE_KIND, "meter"): _meter()}),
    )
    assert [(s.id, type(s)) for s in by_pack.specs] == [(s.id, type(s)) for s in by_hook.specs]
    assert by_pack.specs


def test_a_kind_contributed_by_a_builtin_and_a_pack_is_refused() -> None:
    with pytest.raises(ContentPluginError, match="kind 'meter' registered by both 'house_kinds' and 'house-pack'"):
        plugins.discover(builtins=domain.BUILTINS, pack_report=report({(SOURCE_KIND, "meter"): _meter()}))


def test_a_root_contributed_by_a_builtin_and_a_pack_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ContentPluginError, match="registered by both 'roots' and 'house-pack'"):
        plugins.discover(
            builtins=[("roots", (PromptPacks("r", tmp_path),))],
            pack_report=report({(PROMPT_PACKS, "x"): PromptPacks("x", tmp_path)}),
        )


def test_builtins_are_checked_attributed_and_refused_loudly(tmp_path: Path) -> None:
    got = plugins.discover(builtins=[("house_kinds", (_meter(),)), ("roots", [PromptPacks("r", tmp_path)])])
    assert got.names == (plugins.CORE, "house_kinds", "roots")
    assert got.kinds["meter"].plugin == "house_kinds" and got.pack_roots == (tmp_path.resolve(),)
    cases: list[tuple[list[tuple[str, Any]], str, str]] = [
        ([("odd", (object(),))], "not a SourceKind or PromptPacks", "register"),
        ([("odd", object())], "an iterable of contributions", "register"),
        ([("odd", "meter")], "an iterable of contributions", "register"),
        ([("bad", (_meter("Meter"),))], "must be snake_case", "register"),
        ([("gone", (PromptPacks("g", tmp_path / "missing"),))], "is not a directory", "register"),
        ([("gold", (PromptPacks("g", tmp_path, golden={}),))], "golden arrives by the pack path only", "register"),
        ([("a", ()), ("a", ())], "two built-ins are named 'a'", "duplicate"),
        (
            [("api_again", (SourceKind("api", domain.MeterAttributes, transport="api"),))],
            "registered by both",
            "duplicate",
        ),
    ]
    for builtins, needle, stage in cases:
        with pytest.raises(ContentPluginError, match=needle) as caught:
            plugins.discover(builtins=builtins)
        assert caught.value.stage == stage and caught.value.group == plugins.PROJECT


def test_nothing_is_discovered(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata

    def installed(**_: Any) -> list[Any]:
        raise AssertionError("the content registry read an installed entry-point group")

    monkeypatch.setattr(importlib.metadata, "entry_points", installed)
    monkeypatch.setattr("platform_kit.plugins._installed", installed)  # the loader's captured reader
    assert plugins.discover().names == (plugins.CORE,)


def test_a_root_contributed_twice_is_refused(tmp_path: Path) -> None:
    contributions = {(PROMPT_PACKS, "a"): PromptPacks("a", tmp_path), (PROMPT_PACKS, "b"): PromptPacks("b", tmp_path)}
    with pytest.raises(ContentPluginError, match="registered by both 'house-pack' and 'house-pack'"):
        plugins.discover(pack_report=report(contributions))


@pytest.mark.parametrize(
    ("key", "thing", "needle"),
    [
        ((SOURCE_KIND, "meter"), object(), "a object, not a SourceKind"),
        ((PROMPT_PACKS, "house"), object(), "a object, not a PromptPacks"),
        ((SOURCE_KIND, "gauge"), _meter("meter"), "names kind 'meter'"),
        ((SOURCE_KIND, "Meter"), _meter("Meter"), "must be snake_case"),
        ((PROMPT_PACKS, "rel"), PromptPacks("rel", Path("relative/root")), "is not absolute"),
        ((PROMPT_PACKS, "num"), PromptPacks("num", 42), "root must be a path, got int"),
        (("content_grader", "g"), object(), "has no kind 'content_grader'"),
    ],
    ids=[
        "kind-wrong-type",
        "root-wrong-type",
        "name-mismatch",
        "kind-checks-apply",
        "relative-root",
        "root-not-a-path",
        "unknown-kind",
    ],
)
def test_a_bad_contribution_is_refused_by_the_contract(key: tuple[str, str], thing: object, needle: str) -> None:
    with pytest.raises(ContentRegistryError, match=needle):
        plugins.discover(pack_report=report({key: thing}))


def test_a_pack_that_pins_no_content_contract_is_refused() -> None:
    with pytest.raises(ContentRegistryError, match="pins no 'content' contract"):
        plugins.discover(pack_report=report({(SOURCE_KIND, "meter"): _meter()}, pin=None))


def test_a_contribution_with_no_owning_pack_is_refused() -> None:
    with pytest.raises(ContentRegistryError, match="no owning pack"):
        plugins.discover(pack_report=Report({(SOURCE_KIND, "meter"): _meter()}, {}))


def test_a_root_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ContentRegistryError, match="is not a directory"):
        plugins.discover(pack_report=report({(PROMPT_PACKS, "x"): PromptPacks("x", tmp_path / "missing")}))


def test_other_kinds_are_not_the_shims() -> None:
    assert set(plugins.discover(pack_report=report({("greeting", "hello"): object()})).kinds) == set(
        plugins.discover().kinds
    )


def test_the_core_kinds_come_first_under_the_core_name() -> None:
    got = plugins.discover(builtins=domain.BUILTINS)
    assert got.names == (plugins.CORE, "house_kinds") and plugins.CORE == "content_data.registry.kinds"
    assert list(got.kinds)[:2] == ["gmail_label", "gmail_query"] and got.kinds["api"].plugin == plugins.CORE


def test_a_source_kind_and_a_root_are_pack_contracts_contributions(tmp_path: Path) -> None:
    assert _meter().kind == SOURCE_KIND
    assert PromptPacks("house", tmp_path).kind == PROMPT_PACKS


def test_load_refuses_a_prediscovered_set_with_a_report() -> None:
    """`plugins=` skips collection, so a report beside it would go unchecked: refused, not ignored."""
    found = plugins.discover()
    with pytest.raises(ContentRegistryError, match="pass plugins= or pack_report=, not both"):
        loader.load(
            domain.CONTENT_YAML,
            base=domain.HouseSource,
            spec=domain.HouseSpec,
            plugins=found,
            pack_report=report({(SOURCE_KIND, "meter"): _meter()}, pin=None),
        )
