"""Contract 1.1: a manifest pins FURTHER contracts (`contracts`, id -> MAJOR.MINOR), the reader holds
each pin to what the host speaks, and the surface functions hold any contract's ledger to the rule.
Every refusal is proven to fire, and the accepting paths are proven too (a guard only ever seen
refusing may be refusing for the wrong reason)."""

from __future__ import annotations

import json
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import pytest

from pack_contracts.__main__ import main
from pack_contracts.contract import CONTRACT_VERSION, ContractVersion, parse_spoken
from pack_contracts.discovery import NO_CONTRACTS, ManifestError, parse_manifest, read_manifests
from pack_contracts.manifest import PackManifest
from pack_contracts.surface import load_ledger, verify_ledger

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

CONTENT_10 = {"content": ContractVersion(1, 0)}


def _data(contract: str = "1.1", contracts: object = None) -> dict[str, Any]:
    data: dict[str, Any] = {"id": "example", "version": "1.0.0", "contract": contract, "tier": "declared",
                            "provides": {"greeting": ["hello"]}}  # fmt: skip
    if contracts is not None:
        data["contracts"] = contracts
    return data


def _parse(data: Mapping[str, Any], speaks: Mapping[str, ContractVersion] | None = NO_CONTRACTS) -> PackManifest:
    return parse_manifest(json.dumps(data), suffix=".json", pack="example", contracts=speaks)


def test_this_distribution_is_contract_1_1_and_its_ledger_says_so() -> None:
    assert ContractVersion(1, 1) == CONTRACT_VERSION
    assert [e["contract"] for e in load_ledger()] == ["1.0", "1.1"]


def test_the_map_is_optional_frozen_parsed_and_hashed() -> None:
    bare = _parse(_data())
    assert dict(bare.contracts) == {} and dict(bare.contract_pins) == {}
    pinned = _parse(_data(contracts={"content": "1.0"}), CONTENT_10)
    assert pinned.contract_pins == {"content": ContractVersion(1, 0)}
    assert isinstance(pinned.contracts, MappingProxyType)
    with pytest.raises(TypeError):
        pinned.contracts["other"] = "1.0"  # type: ignore[index]
    assert hash(pinned) != hash(bare)
    assert json.loads(pinned.model_dump_json())["contracts"] == {"content": "1.0"}
    assert PackManifest.model_validate_json(pinned.model_dump_json()) == pinned


@pytest.mark.parametrize(
    ("speaks", "pin"),
    [({"content": ContractVersion(1, 0)}, "1.0"), ({"content": ContractVersion(1, 3)}, "1.2"),
     ({"content": ContractVersion(1, 0), "other": ContractVersion(4, 0)}, "1.0")],
)  # fmt: skip
def test_a_pin_the_host_satisfies_loads(speaks: Mapping[str, ContractVersion], pin: str) -> None:
    assert _parse(_data(contracts={"content": pin}), speaks).contracts == {"content": pin}


@pytest.mark.parametrize(
    ("speaks", "pin", "needle"),
    [
        ({"content": ContractVersion(1, 0)}, "1.1", "pins contract 'content' 1.1; this host speaks 1.0"),
        ({"content": ContractVersion(2, 0)}, "1.0", "pins contract 'content' 1.0; this host speaks 2.0"),
        ({"content": ContractVersion(1, 0)}, "2.0", "this host speaks 1.0"),
        ({"other": ContractVersion(1, 0)}, "1.0", "this host does not speak it (speaks: other 1.0)"),
        (NO_CONTRACTS, "1.0", "this host does not speak it (speaks: none)"),
    ],
)
def test_a_pin_the_host_does_not_satisfy_is_refused_by_name(
    speaks: Mapping[str, ContractVersion], pin: str, needle: str
) -> None:
    with pytest.raises(ManifestError) as caught:
        _parse(_data(contracts={"content": pin}), speaks)
    assert caught.value.stage == "contract" and caught.value.pack == "example"
    assert needle in str(caught.value)


def test_the_default_speaks_nothing_so_an_unnamed_axis_fails_closed() -> None:
    with pytest.raises(ManifestError, match="does not speak it"):
        parse_manifest(json.dumps(_data(contracts={"content": "1.0"})), suffix=".json")


def test_none_skips_the_further_check_but_never_the_shape() -> None:
    assert _parse(_data(contracts={"content": "9.9"}), None).contracts == {"content": "9.9"}
    with pytest.raises(ManifestError) as caught:
        _parse(_data(contracts={"content": "nine"}), None)
    assert caught.value.stage == "validate"


def test_the_map_under_contract_1_0_is_refused_as_a_contract_mismatch() -> None:
    """No 1.0 host could read the map (its model forbids unknown keys): the declared contract lies."""
    with pytest.raises(ManifestError) as caught:
        _parse(_data(contract="1.0", contracts={"content": "1.0"}), CONTENT_10)
    assert caught.value.stage == "contract"
    assert "the `contracts` map is contract 1.1; the pack targets 1.0" in str(caught.value)
    assert _parse(_data(contract="1.0", contracts={}), CONTENT_10).contract == "1.0"  # an empty map is no pin


@pytest.mark.parametrize(
    "contracts", [{"Content": "1.0"}, {"content": "1"}, {"content": "01.0"}, {"content": 1.0}, ["content"]]
)
def test_a_malformed_map_is_left_to_validate(contracts: object) -> None:
    with pytest.raises(ManifestError) as caught:
        _parse(_data(contracts=contracts), CONTENT_10)
    assert caught.value.stage == "validate"


def test_the_host_axis_reaches_an_installed_pack(install: Callable[..., Any], example_manifest: str) -> None:
    text = example_manifest.replace('contract = "1.0"', 'contract = "1.1"') + '[contracts]\ncontent = "1.0"\n'
    site = install(manifest=text)
    assert read_manifests(entry_points=site.entry_points, contracts=CONTENT_10).packs == ("example",)
    with pytest.raises(ManifestError, match="does not speak it"):
        read_manifests(entry_points=site.entry_points)


def test_validate_checks_pins_only_against_speaks(
    tmp_path: Path, example_manifest: str, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "pack.toml"
    good.write_text(
        example_manifest.replace('contract = "1.0"', 'contract = "1.1"') + '[contracts]\ncontent = "1.2"\n',
        encoding="utf-8",
    )
    assert main(["validate", str(good)]) == 0
    assert "contracts content 1.2 (not checked: no --speaks)" in capsys.readouterr().out
    assert main(["validate", "--speaks", "content=1.4", str(good)]) == 0
    out = capsys.readouterr().out
    assert "contracts content 1.2" in out and "not checked" not in out
    assert main(["validate", "--speaks", "content=1.0", str(good)]) == 1
    assert "this host speaks 1.0" in capsys.readouterr().err


@pytest.mark.parametrize("contracts", [{"content\n": "1.0"}, {"c" * 65: "1.0"}], ids=["trailing-newline", "over-64"])
def test_an_id_that_is_no_whole_slug_is_refused_at_validate_not_contract(contracts: object) -> None:
    """The reader's own slug check is a FULL match within the length bound, so the id reaches
    `validate` (which names it), never a misleading 'does not speak it' at `contract`."""
    with pytest.raises(ManifestError) as caught:
        _parse(_data(contracts=contracts), CONTENT_10)
    assert caught.value.stage == "validate"


@pytest.mark.parametrize("speaks", ["content", "content=one", "=1.0", "Content=1.0", "con tent=1.0", "c" * 65 + "=1.0"])
def test_validate_refuses_a_malformed_speaks(speaks: str) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["validate", "--speaks", speaks, "pack.toml"])
    assert caught.value.code == 2


def test_validate_refuses_an_id_spoken_twice(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["validate", "--speaks", "content=1.0", "--speaks", "content=1.4", "pack.toml"])
    assert caught.value.code == 2
    assert "--speaks names content more than once" in capsys.readouterr().err


def test_parse_spoken_accepts_a_slug_and_strips_space() -> None:
    assert parse_spoken(" content-x = 1.2 ") == ("content-x", ContractVersion(1, 2))


# --- another contract's ledger, held by the same functions ---------------------------------------


def _kinds_entry(version: str, **kinds: str) -> dict[str, Any]:
    return {"contract": version, "kinds": kinds}


def _kinds_evolution(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """A further contract's own rule over its own entry shape: kinds may be added, never changed."""
    return [f"kind {k!r} changed or removed" for k, v in old["kinds"].items() if new["kinds"].get(k) != v]


def test_another_contracts_ledger_verifies_with_its_own_evolution_check() -> None:
    entries = [_kinds_entry("1.0", a="A"), _kinds_entry("1.1", a="A", b="B")]
    live = entries[-1]
    ok = verify_ledger(entries, live, ContractVersion(1, 1), evolve=_kinds_evolution, regenerate="python -m x")
    assert ok == []
    broken = [_kinds_entry("1.0", a="A"), _kinds_entry("1.1", a="A2")]
    errors = verify_ledger(broken, broken[-1], ContractVersion(1, 1), evolve=_kinds_evolution)
    assert errors == ["1.0 -> 1.1: kind 'a' changed or removed"]
    moved = verify_ledger(entries, _kinds_entry("1.1", a="A", b="B", c="C"), ContractVersion(1, 1),
                          evolve=_kinds_evolution, regenerate="python -m x surface")  # fmt: skip
    assert any("(`python -m x surface`)" in e for e in moved), moved


def test_load_ledger_reads_another_packages_resource() -> None:
    assert load_ledger("pack_contracts", "surface-ledger.json") == load_ledger()
    with pytest.raises(FileNotFoundError):
        load_ledger("pack_contracts", "no-such-ledger.json")
