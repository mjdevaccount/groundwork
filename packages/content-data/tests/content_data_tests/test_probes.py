"""content_probe (content 1.9; 1.10 makes the spec a pack Contribution): a pack's absence detectors as
data. Every refusal the kind names is proven to fire, and the holding shapes are proven to pass (a check
only ever seen refusing proves nothing); the contributed spec is the SAME object the host's watch
registry and runner take."""

from __future__ import annotations

import asyncio
import re

import pytest

from content_data import probes
from content_data.contract import CONTENT_CONTRACT, check
from content_data.probes import PROBE, Probe, Status, WatchdogSpec, probe_errors
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion
from pack_contracts.hooks import Contribution, contribution_key
from platform_kit.watch.spec import WatchRegistry, WatchVocab


async def _quiet(session: object) -> Probe:
    return Probe(Status.OK, "the queue drained")


def _spec(spec_id: str = "notes-parked", **kw: object) -> WatchdogSpec:
    fields: dict[str, object] = {"description": "an item the extractor gave up on", "owner": "service",
                                 "severity": "p3", "market_gated": False, "probe": _quiet,
                                 "kind": PROBE}  # fmt: skip
    return WatchdogSpec(spec_id, **(fields | kw))


# --- one probe -------------------------------------------------------------------------------------


def test_a_well_formed_probe_holds_and_evaluates() -> None:
    s = _spec()
    assert probe_errors(s) == []
    assert asyncio.run(s.probe(None)).status is Status.OK  # type: ignore[misc]


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"spec_id": "Notes Parked"}, "is not a kebab-case slug"),
        ({"spec_id": "np"}, "is not a kebab-case slug"),
        ({"description": "  "}, "has no description"),
        ({"probe": None}, "has no callable probe"),
        ({"kind": "watchdog"}, "is not 'content_probe'"),
    ],
    ids=["id-shape", "id-short", "description", "probe", "kind"],
)
def test_each_malformed_field_is_named(change: dict[str, object], needle: str) -> None:
    kw = dict(change)
    spec_id = str(kw.pop("spec_id", "notes-parked"))
    errors = probe_errors(_spec(spec_id, **kw))
    assert len(errors) == 1 and needle in errors[0], errors


def test_a_probe_spec_is_a_pack_contribution_keyed_by_kind_and_id() -> None:
    """1.10: the pack loader collects `pack_contracts.hooks.Contribution`s keyed (kind, name); a
    1.9 spec had neither and every one was refused at load."""
    s = _spec()
    assert isinstance(s, Contribution)
    assert contribution_key(s) == (PROBE, "notes-parked")


# --- through check ---------------------------------------------------------------------------------


def test_check_holds_a_probe_under_its_own_id() -> None:
    s = _spec()
    assert check(report({(PROBE, "notes-parked"): s}))[PROBE] == {"notes-parked": s}


def test_check_refuses_a_misnamed_malformed_or_mistyped_probe() -> None:
    with pytest.raises(ContentRegistryError, match="names probe 'notes-parked'"):
        check(report({(PROBE, "other-id"): _spec()}))
    with pytest.raises(ContentRegistryError, match="has no callable probe"):
        check(report({(PROBE, "notes-parked"): _spec(probe=None)}))
    with pytest.raises(ContentRegistryError, match="a str, not a WatchdogSpec"):
        check(report({(PROBE, "notes-parked"): "notes-parked"}))


def test_two_packs_contribute_probes_side_by_side() -> None:
    ka, kb = (PROBE, "notes-parked"), (PROBE, "digest-silent")
    two = Report({ka: _spec(), kb: _spec("digest-silent")}, {ka: "pack-a", kb: "pack-b"},
                 {"pack-a": {"content": CONTENT_CONTRACT}, "pack-b": {"content": CONTENT_CONTRACT}})  # fmt: skip
    assert sorted(check(two)[PROBE]) == ["digest-silent", "notes-parked"]


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(PROBE, "notes-parked"): _spec()}, pin=ContractVersion(1, 8))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.9; the pack pins 1.8")):
        check(old)


def test_the_host_vocabulary_is_held_by_the_host_registry_not_the_contract() -> None:
    """The contract passes an owner the host does not know; the host's registry refuses it at
    registration, so the check that names it lives where the names do."""
    held = check(report({(PROBE, "notes-parked"): _spec(owner="stranger")}))[PROBE]["notes-parked"]
    registry = WatchRegistry(WatchVocab(owners=frozenset({"service"})))
    with pytest.raises(ValueError, match="stranger"):
        registry.register(held)


def test_the_module_says_what_it_exports() -> None:
    assert set(probes.__all__) == {"PROBE", "Probe", "Status", "WatchdogSpec", "probe_errors"}
