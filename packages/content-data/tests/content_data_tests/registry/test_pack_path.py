"""The shim: a source kind and a prompt-pack root arrive by the PACK path (a `platform_kit.packs`
report's contributions) into the same `Plugins` the hooks fill, under the same checks and the same
duplicate refusal; a registry loaded by the pack path equals the one loaded by the hook path; and
`via_hooks` names every plugin still on the deprecated hooks (the core's built-in never)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from content_data.registry import loader, plugins
from content_data.registry.plugins import PROMPT_PACKS, SOURCE_KIND, ContentPluginError, PromptPacks, SourceKind
from content_data_tests.synthetic import domain

if TYPE_CHECKING:
    from pathlib import Path


def _meter(name: str = "meter") -> SourceKind:
    return SourceKind(name, domain.MeterAttributes, transport="api", normalize=domain.normalize_meter)


def test_a_kind_and_a_root_by_the_pack_path_land_attributed_to_their_pack(tmp_path: Path) -> None:
    contributions = {(SOURCE_KIND, "meter"): _meter(), (PROMPT_PACKS, "house"): PromptPacks("house", tmp_path)}
    owner = dict.fromkeys(contributions, "house-pack")
    got = plugins.discover("", contributions=contributions, owner=owner)
    assert got.kinds["meter"].plugin == "house-pack"
    assert tmp_path.resolve() in got.pack_roots
    assert got.via_hooks == ()  # only the core's built-in used a hook


def test_an_unowned_contribution_is_attributed_by_its_key(tmp_path: Path) -> None:
    got = plugins.discover("", contributions={(SOURCE_KIND, "meter"): _meter()})
    assert got.kinds["meter"].plugin == "pack:meter"


def test_the_pack_path_loads_the_same_registry_as_the_hook_path() -> None:
    """The parity proof for the shim: the house domain's `meter` kind moved from its hook built-in to
    a contribution loads the same specs."""
    by_hook = domain.load()
    by_pack = loader.load(
        domain.CONTENT_YAML,
        base=domain.HouseSource,
        spec=domain.HouseSpec,
        pin="",
        contributions={(SOURCE_KIND, "meter"): _meter()},
    )
    assert [(s.id, type(s)) for s in by_pack.specs] == [(s.id, type(s)) for s in by_hook.specs]
    assert by_pack.specs


def test_a_kind_registered_by_a_hook_and_a_pack_is_refused() -> None:
    with pytest.raises(ContentPluginError, match="kind 'meter' registered by both 'house_kinds' and 'house-pack'"):
        plugins.discover(
            "",
            builtins=domain.BUILTINS,
            contributions={(SOURCE_KIND, "meter"): _meter()},
            owner={(SOURCE_KIND, "meter"): "house-pack"},
        )


def test_a_root_contributed_twice_is_refused(tmp_path: Path) -> None:
    contributions = {(PROMPT_PACKS, "a"): PromptPacks("a", tmp_path), (PROMPT_PACKS, "b"): PromptPacks("b", tmp_path)}
    with pytest.raises(ContentPluginError, match="registered by both"):
        plugins.discover("", contributions=contributions)


@pytest.mark.parametrize(
    ("key", "thing", "needle"),
    [
        ((SOURCE_KIND, "meter"), object(), "not a SourceKind"),
        ((PROMPT_PACKS, "house"), object(), "not PromptPacks"),
        ((SOURCE_KIND, "gauge"), _meter("meter"), "names kind 'meter'"),
        ((SOURCE_KIND, "Meter"), _meter("Meter"), "must be snake_case"),
    ],
    ids=["kind-wrong-type", "root-wrong-type", "name-mismatch", "kind-checks-apply"],
)
def test_a_bad_contribution_is_refused(key: tuple[str, str], thing: object, needle: str) -> None:
    with pytest.raises(ContentPluginError, match=needle):
        plugins.discover("", contributions={key: thing})


def test_a_root_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ContentPluginError, match="is not a directory"):
        plugins.discover("", contributions={(PROMPT_PACKS, "x"): PromptPacks("x", tmp_path / "missing")})


def test_other_kinds_are_not_the_shims() -> None:
    assert set(plugins.discover("", contributions={("greeting", "hello"): object()}).kinds) == set(
        plugins.discover("").kinds
    )


def test_via_hooks_names_a_plugin_still_on_the_hooks_and_never_the_core() -> None:
    got = plugins.discover("", builtins=domain.BUILTINS)
    assert got.via_hooks == ("house_kinds",)
    assert plugins.CORE_BUILTINS[0][0] in got.names and plugins.CORE_BUILTINS[0][0] not in got.via_hooks


def test_a_source_kind_and_a_root_are_pack_contracts_contributions(tmp_path: Path) -> None:
    assert _meter().kind == SOURCE_KIND
    assert PromptPacks("house", tmp_path).kind == PROMPT_PACKS
