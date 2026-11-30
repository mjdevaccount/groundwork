"""The content contract: its ledger holds and matches the live surface, every evolution rule FIRES
(and the minor evolutions pass), `check` refuses by name, and a pack pinning it loads through
pack-contracts' reader exactly when the host passes `SPEAKS`."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from content_data import claims, contract, entities, filters, items, loops, market, probes, publishers, resolvers
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, KINDS, SPEAKS, check, evolution_errors
from content_data.rag import corpus
from content_data.registry import configs, plugins
from content_data.registry.loader import ContentRegistryError
from content_data.registry.model import SourceBase
from content_data_tests.synthetic import domain
from content_data_tests.synthetic.report import report
from pack_contracts.contract import ContractVersion
from pack_contracts.discovery import NO_CONTRACTS, ManifestError, parse_manifest
from pack_contracts.surface import append_only_errors, ledger_entries, load_ledger

LEDGER_PATH = "packages/content-data/src/content_data/contract-ledger.json"
HISTORY_REQUIRED = "CONTENT_CONTRACT_LEDGER_HISTORY_REQUIRED"


# --- the ledger -------------------------------------------------------------------------------------


def test_the_ledger_holds_and_ends_with_the_live_surface() -> None:
    assert contract.ledger_errors() == []
    held = [e["contract"] for e in load_ledger("content_data", contract.LEDGER_RESOURCE)]
    assert held == [
        "1.0",
        "1.1",
        "1.2",
        "1.3",
        "1.4",
        "1.5",
        "1.6",
        "1.7",
        "1.8",
        "1.9",
        "1.10",
        "1.11",
        "1.12",
        "1.13",
    ]
    assert contract.main(["verify"]) == 0


def test_a_kind_enters_only_in_the_minor_whose_step_first_uses_it() -> None:
    """The pushback recorded in the design: 1.0 froze three kinds; 1.1 adds the claim producer (S1),
    1.2 the claim resolver (S2), 1.3 the entity resolver (S4); 1.4 (S5a) adds a field, not a kind;
    1.5 the market actions (S5b); 1.6 (S5c-1) adds a field, not a kind; 1.7 the learning loop (S3b);
    1.8 the publisher (S6 prep); 1.9 the probe (S6); 1.10 (S6) adds a field, not a kind; 1.11 the
    rag corpus (S7); 1.12 the item filter (S8); 1.13 the item reader (S8)."""
    since = {n: str(k.since) for n, k in KINDS.items()}
    assert since == {configs.KIND: "1.0", plugins.SOURCE_KIND: "1.0", plugins.PROMPT_PACKS: "1.0",
                     claims.CLAIM_PRODUCER: "1.1", resolvers.CLAIM_RESOLVER: "1.2",
                     entities.ENTITY_RESOLVER: "1.3", market.MARKET_ACTIONS: "1.5",
                     loops.LEARNING_LOOP: "1.7", publishers.PUBLISHER: "1.8", probes.PROBE: "1.9",
                     corpus.RAG_CORPUS: "1.11", filters.ITEM_FILTER: "1.12", items.ITEM_READER: "1.13"}  # fmt: skip
    assert all(n.startswith(contract.PREFIX) for n in KINDS)
    assert all("tier" not in k for k in contract.live_surface()["kinds"].values())  # nothing reads one yet


def test_surface_prints_the_live_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.main(["surface"]) == 0
    assert json.loads(capsys.readouterr().out) == contract.live_surface()


def test_a_moved_surface_fails_verify_and_names_the_command() -> None:
    moved = contract.live_surface()
    moved["kinds"]["content_new"] = {"since": "1.0", "shape": {"class": "x.Y", "value": {"frozen": True, "fields": []}}}
    errors = contract.ledger_errors([moved])
    assert any("python -m content_data.contract surface" in e for e in errors), errors
    assert contract.ledger_errors([]) == ["the ledger is empty"]


def test_a_kind_newer_than_the_contract_fails_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    ahead = dict(KINDS) | {"content_x": contract.Kind("content_x", ContractVersion(1, 14), plugins.PromptPacks)}
    monkeypatch.setattr(contract, "KINDS", ahead)
    assert "kind 'content_x': since 1.14 is newer than the contract 1.13" in contract.ledger_errors()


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


def _fields(e: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = e["kinds"][kind]["shape"]["value"]["fields"]
    return fields


_NEW_KIND = {"since": "1.1", "shape": {"class": "x.Grader", "value": {"frozen": True, "fields": []}}}


def test_an_unchanged_surface_and_the_minor_evolutions_pass() -> None:
    old = _live()
    assert evolution_errors(old, _live()) == []
    added = _live() | {"contract": "1.1"}
    added["kinds"]["content_grader"] = copy.deepcopy(_NEW_KIND)
    assert evolution_errors(old, added) == []
    appended = _live()
    _fields(appended, _value_kind()).append(
        {"name": "extra", "annotation": "str", "init": True, "kw_only": True, "required": False, "default": "''"}
    )
    assert evolution_errors(old, appended) == []


def _mutations() -> list[tuple[str, Any]]:
    vk, pk = _value_kind(), _protocol_kind()
    first = _fields(contract.live_surface(), vk)[0]["name"]

    def rename(e: dict[str, Any]) -> None:
        e["id"] = "other"

    def remove(e: dict[str, Any]) -> None:
        del e["kinds"][vk]

    def since(e: dict[str, Any]) -> None:
        e["kinds"][vk]["since"] = "1.9"

    def new_since(e: dict[str, Any]) -> None:
        e["contract"] = "1.2"
        e["kinds"]["content_grader"] = copy.deepcopy(_NEW_KIND)

    def member(e: dict[str, Any]) -> None:
        e["kinds"][pk]["shape"]["protocol"]["new_member"] = "property -> str"

    def reshape(e: dict[str, Any]) -> None:
        e["kinds"][pk]["shape"] = {"class": e["kinds"][pk]["shape"]["class"], "value": {"frozen": True, "fields": []}}

    def swap_class(e: dict[str, Any]) -> None:
        e["kinds"][vk]["shape"]["class"] = "elsewhere.Lookalike"

    def thaw(e: dict[str, Any]) -> None:
        e["kinds"][vk]["shape"]["value"]["frozen"] = False

    def no_eq(e: dict[str, Any]) -> None:
        e["kinds"][vk]["shape"]["value"]["eq"] = False

    def no_init(e: dict[str, Any]) -> None:
        _fields(e, vk)[0]["init"] = False

    def retype(e: dict[str, Any]) -> None:
        _fields(e, vk)[0]["annotation"] = "bytes"

    def kw_only(e: dict[str, Any]) -> None:
        _fields(e, vk)[0]["kw_only"] = True

    def reorder(e: dict[str, Any]) -> None:
        f = _fields(e, vk)
        f[0], f[1] = f[1], f[0]

    def drop_field(e: dict[str, Any]) -> None:
        del _fields(e, vk)[0]

    def drop_value(e: dict[str, Any]) -> None:
        del e["values"]["ClaimDraft"]

    def retype_value(e: dict[str, Any]) -> None:
        e["values"]["Evidence"]["value"]["fields"][0]["annotation"] = "bytes"

    def required(e: dict[str, Any]) -> None:
        _fields(e, vk).append({"name": "must", "annotation": "str", "init": True, "kw_only": False, "required": True})

    return [
        ("the contract id changed", rename),
        (f"kind {vk!r} was removed", remove),
        ("since changed", since),
        ("kind 'content_grader': new in 1.2 but since 1.1", new_since),
        ("a Protocol member was added, removed or changed", member),
        ("between a Protocol and a value type", reshape),
        ("its class changed", swap_class),
        ("frozen changed True -> False", thaw),
        ("eq changed True -> False", no_eq),
        (f"field {first!r} (position 0) was removed, moved or changed", no_init),
        (f"field {first!r} (position 0) was removed, moved or changed", retype),
        (f"field {first!r} (position 0) was removed, moved or changed", kw_only),
        (f"field {first!r} (position 0) was removed, moved or changed", reorder),
        (f"field {first!r} (position 0) was removed, moved or changed", drop_field),
        ("new required fields ['must']", required),
        ("value type 'ClaimDraft' was removed", drop_value),
        ("field 'source' (position 0) was removed, moved or changed", retype_value),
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


def _require(required: bool, why: str) -> None:
    if required:
        pytest.fail(f"{HISTORY_REQUIRED}=1 but {why}")
    pytest.skip(why)


def test_every_released_ledger_is_a_prefix_of_the_committed_one() -> None:
    """An entry edited in place passes `verify_ledger` (both copies move together); it fails here
    against the copy at every `content-data-v*` tag and on `base` that HEAD descends from. A git
    error on a ref it found is a failure, never a skip: only a ref with no ledger yet is passed over."""
    required = os.environ.get(HISTORY_REQUIRED) == "1"
    if shutil.which("git") is None or _git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        _require(required, "this is not a git checkout")
    if _git("rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        _require(required, "the clone is shallow (fetch-depth: 0)")
    refs = [t for t in _git("tag", "--list", "content-data-v*").stdout.split() if t]
    if _git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/base").returncode == 0:
        refs.append("origin/base")
    elif required:
        pytest.fail(f"{HISTORY_REQUIRED}=1 but refs/remotes/origin/base is not fetched")
    current = load_ledger("content_data", contract.LEDGER_RESOURCE)
    errors: list[str] = []
    for ref in refs:
        ancestor = _git("merge-base", "--is-ancestor", ref, "HEAD")
        assert ancestor.returncode in (0, 1), f"git merge-base {ref}: {ancestor.stderr.strip()}"
        if ancestor.returncode == 1:
            continue
        listed = _git("ls-tree", "--full-tree", "--name-only", ref, "--", LEDGER_PATH)
        assert listed.returncode == 0, f"git ls-tree {ref}: {listed.stderr.strip()}"
        if not listed.stdout.strip():  # this ref predates the content contract
            continue
        shown = _git("show", f"{ref}:{LEDGER_PATH}")
        assert shown.returncode == 0, f"git show {ref}: {shown.stderr.strip()}"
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
        report(
            {
                (configs.KIND, "house"): _config(),
                (plugins.SOURCE_KIND, "meter"): _meter(),
                (plugins.PROMPT_PACKS, "house"): packs_root,
                ("greeting", "hello"): object(),  # not this contract's
            }
        )
    )
    assert set(got) == {configs.KIND, plugins.SOURCE_KIND, plugins.PROMPT_PACKS}
    assert got[plugins.PROMPT_PACKS] == {"house": packs_root}
    meter = got[plugins.SOURCE_KIND]["meter"]
    assert isinstance(meter, plugins.SourceKind) and meter.plugin == "house-pack"  # attributed to its pack
    assert check(report({})) == {}
    assert check(report({("greeting", "hello"): object()}, pin=None)) == {}  # an unpinned pack of other kinds


def test_check_refuses_a_content_kind_the_contract_does_not_define_naming_the_pack() -> None:
    with pytest.raises(
        ContentRegistryError, match=r"content_grader/g \(pack 'radar'\): content contract 1\.13 has no kind"
    ):
        check(report({("content_grader", "g"): object()}, "radar"))


@pytest.mark.parametrize(
    ("pin", "needle"),
    [
        (None, "the pack's manifest pins no 'content' contract"),
        (ContractVersion(1, 14), "pins 1.14; this host speaks 1.13"),
        (ContractVersion(2, 0), "pins 2.0; this host speaks 1.13"),
    ],
    ids=["unpinned", "newer-minor", "other-major"],
)
def test_check_refuses_a_pack_whose_pin_this_host_did_not_check(pin: ContractVersion | None, needle: str) -> None:
    with pytest.raises(ContentRegistryError, match=re.escape(f"content_source_kind/meter (pack 'radar'): {needle}")):
        check(report({(plugins.SOURCE_KIND, "meter"): _meter()}, "radar", pin=pin))


def test_check_refuses_a_kind_newer_than_the_pack_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    later = contract.Kind(plugins.SOURCE_KIND, ContractVersion(1, 1), plugins.SourceKind)
    monkeypatch.setattr(contract, "KINDS", dict(KINDS) | {plugins.SOURCE_KIND: later})
    monkeypatch.setattr(contract, "CONTENT_CONTRACT", ContractVersion(1, 1))
    with pytest.raises(ContentRegistryError, match=r"arrived in 1\.1; the pack pins 1\.0"):
        check(report({(plugins.SOURCE_KIND, "meter"): _meter()}, pin=ContractVersion(1, 0)))


@pytest.mark.parametrize("kind", [plugins.SOURCE_KIND, plugins.PROMPT_PACKS])
def test_check_refuses_a_contribution_of_the_wrong_type(kind: str) -> None:
    with pytest.raises(ContentRegistryError, match=rf"{kind}/x \(pack 'house-pack'\): a object, not a"):
        check(report({(kind, "x"): object()}))


def test_check_runs_the_deep_config_check(tmp_path: Path) -> None:
    with pytest.raises(ContentRegistryError):
        check(report({(configs.KIND, "house"): _config(content_yaml=tmp_path / "missing.yaml")}))


# --- SPEAKS: what a host hands the pack reader --------------------------------------------------------


def _manifest(pin: str) -> str:
    return (
        'id = "house"\nversion = "1.0.0"\ncontract = "1.1"\ntier = "declared"\n'
        f'[provides]\ncontent_source_kind = ["meter"]\n[contracts]\n{CONTRACT_ID} = "{pin}"\n'
    )


def test_speaks_is_this_contract_by_its_id() -> None:
    assert dict(SPEAKS) == {CONTRACT_ID: CONTENT_CONTRACT} == {"content": ContractVersion(1, 13)}
    with pytest.raises(TypeError):
        SPEAKS["other"] = ContractVersion(1, 0)  # type: ignore[index]


def test_a_pack_pinning_content_loads_exactly_when_the_host_speaks_it() -> None:
    assert parse_manifest(_manifest("1.13"), suffix=".toml", contracts=SPEAKS).contract_pins == SPEAKS
    old = parse_manifest(_manifest("1.0"), suffix=".toml", contracts=SPEAKS)  # a 1.0 pack still loads on 1.13
    assert old.contract_pins == {CONTRACT_ID: ContractVersion(1, 0)}
    with pytest.raises(ManifestError, match=r"this host speaks 1\.13"):
        parse_manifest(_manifest("1.14"), suffix=".toml", contracts=SPEAKS)
    with pytest.raises(ManifestError, match="does not speak it"):
        parse_manifest(_manifest("1.0"), suffix=".toml", contracts=NO_CONTRACTS)
