"""The content contract: its ledger holds and matches the live surface, every evolution rule FIRES
(and the minor evolutions pass), `check` refuses by name, and a pack pinning it loads through
pack-contracts' reader exactly when the host passes `SPEAKS`."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from content_data import contract
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, KINDS, SPEAKS, check, evolution_errors
from content_data.registry import configs, plugins
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic import domain
from pack_contracts.contract import ContractVersion
from pack_contracts.discovery import NO_CONTRACTS, ManifestError, parse_manifest
from pack_contracts.surface import append_only_errors, ledger_entries, load_ledger

if TYPE_CHECKING:
    from content_data.registry.model import SourceBase

LEDGER_PATH = "packages/content-data/src/content_data/contract-ledger.json"
HISTORY_REQUIRED = "CONTENT_CONTRACT_LEDGER_HISTORY_REQUIRED"


# --- the ledger -------------------------------------------------------------------------------------


def test_the_ledger_holds_and_ends_with_the_live_surface() -> None:
    assert contract.ledger_errors() == []
    assert [e["contract"] for e in load_ledger("content_data", contract.LEDGER_RESOURCE)] == ["1.0"]
    assert contract.main(["verify"]) == 0


def test_1_0_ships_only_kinds_with_a_live_producer_and_consumer() -> None:
    """The pushback recorded in the design: a kind enters in the minor whose step first uses it."""
    assert set(KINDS) == {configs.KIND, plugins.SOURCE_KIND, plugins.PROMPT_PACKS}
    assert {k.tier for k in KINDS.values()} == {"core"}
    assert all(n.startswith(contract.PREFIX) for n in KINDS)


def test_surface_prints_the_live_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.main(["surface"]) == 0
    assert json.loads(capsys.readouterr().out) == contract.live_surface()


def test_a_moved_surface_fails_verify_and_names_the_command() -> None:
    moved = contract.live_surface()
    moved["kinds"]["content_new"] = {"tier": "optional", "since": "1.0", "shape": {"value": {}}}
    entries = [moved]
    errors = contract.ledger_errors(entries)
    assert any("python -m content_data.contract surface" in e for e in errors), errors
    assert contract.ledger_errors([]) == ["the ledger is empty"]


def test_verify_exits_1_and_prints_each_finding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(contract, "ledger_errors", lambda: ["finding one", "finding two"])
    assert contract.main(["verify"]) == 1
    assert capsys.readouterr().err.splitlines() == ["finding one", "finding two"]


# --- the evolution rule: every major FIRES, every minor passes ----------------------------------------


def _live() -> dict[str, Any]:
    return copy.deepcopy(contract.live_surface())


def _value_kind() -> str:
    return str(next(n for n, k in contract.live_surface()["kinds"].items() if "value" in k["shape"]))


def _protocol_kind() -> str:
    return str(next(n for n, k in contract.live_surface()["kinds"].items() if "protocol" in k["shape"]))


def test_an_unchanged_surface_and_the_minor_evolutions_pass() -> None:
    old = _live()
    assert evolution_errors(old, _live()) == []
    added = _live()
    added["kinds"]["content_grader"] = {"tier": "optional", "since": "1.1", "shape": {"value": {}}}
    assert evolution_errors(old, added) == []
    defaulted = _live()
    defaulted["kinds"][_value_kind()]["shape"]["value"]["extra"] = {
        "annotation": "str",
        "required": False,
        "default": "''",
    }
    assert evolution_errors(old, defaulted) == []
    opt = _live()
    opt["kinds"]["content_grader"] = {"tier": "optional", "since": "1.1", "shape": {"value": {}}}
    promoted = copy.deepcopy(opt)
    promoted["kinds"]["content_grader"]["tier"] = "core"
    assert evolution_errors(opt, promoted) == []


def _mutations() -> list[tuple[str, Any]]:
    vk, pk = _value_kind(), _protocol_kind()
    field = next(iter(contract.live_surface()["kinds"][vk]["shape"]["value"]))

    def rename(e: dict[str, Any]) -> None:
        e["id"] = "other"

    def remove(e: dict[str, Any]) -> None:
        del e["kinds"][vk]

    def since(e: dict[str, Any]) -> None:
        e["kinds"][vk]["since"] = "1.1"

    def demote(e: dict[str, Any]) -> None:
        e["kinds"][vk]["tier"] = "optional"

    def member(e: dict[str, Any]) -> None:
        e["kinds"][pk]["shape"]["protocol"]["new_member"] = {"kind": "attribute"}

    def reshape(e: dict[str, Any]) -> None:
        e["kinds"][pk]["shape"] = {"value": {}}

    def retype(e: dict[str, Any]) -> None:
        e["kinds"][vk]["shape"]["value"][field]["annotation"] = "bytes"

    def drop_field(e: dict[str, Any]) -> None:
        del e["kinds"][vk]["shape"]["value"][field]

    def required(e: dict[str, Any]) -> None:
        e["kinds"][vk]["shape"]["value"]["must"] = {"annotation": "str", "required": True}

    return [
        ("the contract id changed", rename),
        (f"kind {vk!r} was removed", remove),
        ("since changed", since),
        ("a minor only promotes optional to core", demote),
        ("a Protocol member was added, removed or changed", member),
        ("between a Protocol and a value type", reshape),
        (f"field {field!r} was removed or changed", retype),
        (f"field {field!r} was removed or changed", drop_field),
        ("new required fields ['must']", required),
    ]


@pytest.mark.parametrize(("needle", "mutate"), _mutations(), ids=[m.__name__ for _, m in _mutations()])
def test_every_breaking_evolution_fires(needle: str, mutate: Any) -> None:
    new = _live()
    mutate(new)
    errors = evolution_errors(_live(), new)
    assert any(needle in e for e in errors), errors


# --- the released ledgers, read from git (append-only over real history) ------------------------------


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    assert git is not None
    return subprocess.run([git, *args], capture_output=True, encoding="utf-8", check=False, cwd=Path(__file__).parent)


def test_every_released_ledger_is_a_prefix_of_the_committed_one() -> None:
    """An entry edited in place passes `verify_ledger` (both copies move together); it fails here
    against the copy at every `content-data-v*` tag and on `base` that HEAD descends from."""
    required = os.environ.get(HISTORY_REQUIRED) == "1"
    if shutil.which("git") is None or _git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        if required:
            pytest.fail(f"{HISTORY_REQUIRED}=1 but this is not a git checkout")
        pytest.skip("not a git checkout: the released ledgers are not reachable")
    if _git("rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        if required:
            pytest.fail(f"{HISTORY_REQUIRED}=1 but the clone is shallow (fetch-depth: 0)")
        pytest.skip("a shallow clone: the released ledgers are not reachable")
    refs = [t for t in _git("tag", "--list", "content-data-v*").stdout.split() if t]
    if _git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/base").returncode == 0:
        refs.append("origin/base")
    elif required:
        pytest.fail(f"{HISTORY_REQUIRED}=1 but refs/remotes/origin/base is not fetched")
    current = load_ledger("content_data", contract.LEDGER_RESOURCE)
    errors: list[str] = []
    for ref in refs:
        if _git("merge-base", "--is-ancestor", ref, "HEAD").returncode != 0:
            continue
        shown = _git("show", f"{ref}:{LEDGER_PATH}")
        if shown.returncode != 0:  # this ref predates the content contract
            continue
        errors += append_only_errors(ledger_entries(shown.stdout), current, ref=ref)
    assert errors == []


# --- check(): every content_* contribution held to its kind ---------------------------------------------


@dataclass(frozen=True)
class _Config:
    kind: str
    name: str
    content_yaml: Path
    source_model: type[SourceBase]
    builtins: tuple[tuple[str, object], ...]


def _config(**over: Any) -> _Config:
    fields: dict[str, Any] = {"kind": configs.KIND, "name": "house", "content_yaml": domain.CONTENT_YAML,
                              "source_model": domain.HouseSource, "builtins": domain.BUILTINS}  # fmt: skip
    return _Config(**(fields | over))


def _meter() -> plugins.SourceKind:
    return plugins.SourceKind("meter", domain.MeterAttributes, transport="api", normalize=domain.normalize_meter)


def test_check_returns_every_content_contribution_by_kind_and_skips_other_kinds(tmp_path: Path) -> None:
    packs_root = plugins.PromptPacks("house", tmp_path)
    got = check(
        {
            (configs.KIND, "house"): _config(),
            (plugins.SOURCE_KIND, "meter"): _meter(),
            (plugins.PROMPT_PACKS, "house"): packs_root,
            ("greeting", "hello"): object(),  # not this contract's
        }
    )
    assert set(got) == {configs.KIND, plugins.SOURCE_KIND, plugins.PROMPT_PACKS}
    assert got[plugins.PROMPT_PACKS] == {"house": packs_root}
    assert check({}) == {}


def test_check_refuses_a_content_kind_the_contract_does_not_define_naming_the_pack() -> None:
    key = ("content_grader", "g")
    with pytest.raises(
        ContentRegistryError, match=r"content_grader/g \(pack 'radar'\): content contract 1\.0 has no kind"
    ):
        check({key: object()}, {key: "radar"})


@pytest.mark.parametrize("kind", [plugins.SOURCE_KIND, plugins.PROMPT_PACKS])
def test_check_refuses_a_contribution_of_the_wrong_type(kind: str) -> None:
    with pytest.raises(ContentRegistryError, match=rf"{kind}/x: a object, not a"):
        check({(kind, "x"): object()})


def test_check_runs_the_deep_config_check(tmp_path: Path) -> None:
    with pytest.raises(ContentRegistryError):
        check({(configs.KIND, "house"): _config(content_yaml=tmp_path / "missing.yaml")})


# --- SPEAKS: what a host hands the pack reader --------------------------------------------------------


def _manifest(pin: str) -> str:
    return (
        'id = "house"\nversion = "1.0.0"\ncontract = "1.1"\ntier = "declared"\n'
        f'[provides]\ncontent_source_kind = ["meter"]\n[contracts]\n{CONTRACT_ID} = "{pin}"\n'
    )


def test_speaks_is_this_contract_by_its_id() -> None:
    assert dict(SPEAKS) == {CONTRACT_ID: CONTENT_CONTRACT} == {"content": ContractVersion(1, 0)}
    with pytest.raises(TypeError):
        SPEAKS["other"] = ContractVersion(1, 0)  # type: ignore[index]


def test_a_pack_pinning_content_loads_exactly_when_the_host_speaks_it() -> None:
    assert parse_manifest(_manifest("1.0"), suffix=".toml", contracts=SPEAKS).contract_pins == SPEAKS
    with pytest.raises(ManifestError, match=r"this host speaks 1\.0"):
        parse_manifest(_manifest("1.1"), suffix=".toml", contracts=SPEAKS)
    with pytest.raises(ManifestError, match="does not speak it"):
        parse_manifest(_manifest("1.0"), suffix=".toml", contracts=NO_CONTRACTS)
