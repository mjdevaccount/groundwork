"""content_publisher (content 1.8): who a pack publishes AS, as data. Every refusal the kind names is
proven to fire, and the holding shapes are proven to pass (a check only ever seen refusing proves
nothing)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from content_data import publishers
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, check
from content_data.publishers import PUBLISHER, Publisher, owner_of, publisher_errors, publisher_errors_across
from content_data.registry import plugins
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic import domain
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion

PP = plugins.PROMPT_PACKS


def _root(tmp_path: Path, *ids: str) -> Path:
    for pid in ids:
        (tmp_path / pid).mkdir(parents=True)
        (tmp_path / pid / "pack.yaml").write_text("id: x\n", encoding="utf-8")
    return tmp_path


def _pub(name: str = "radar", prefix: str = "radar", **kw: object) -> Publisher:
    fields: dict[str, object] = {"prompt_root": "house", "prompt_overrides": {}, "branding": {"label": "Radar"}}
    return Publisher(name, prefix, **(fields | kw))


# --- one publisher ---------------------------------------------------------------------------------


def test_a_well_formed_publisher_holds() -> None:
    p = _pub()
    assert publisher_errors(p) == []
    assert p.kind == PUBLISHER and p.source_binding is None


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"name": "Not A Slug"}, "is not a slug"),
        ({"voice_prefix": "Radar Voice"}, "voice_prefix 'Radar Voice'"),
        ({"prompt_root": ""}, "does not name a prompt-pack contribution"),
        ({"prompt_overrides": {"a.b": ""}}, "prompt_overrides 'a.b'"),
        ({"prompt_overrides": ["a.b"]}, "prompt_overrides is not a mapping"),
        ({"branding": {"label": 3}}, "branding 'label'"),
        ({"source_binding": ""}, "does not name a source kind"),
    ],
    ids=["name", "prefix", "root", "override-value", "override-type", "branding", "binding"],
)
def test_each_malformed_field_is_named(change: dict[str, object], needle: str) -> None:
    kw: dict[str, object] = {"name": "radar", "voice_prefix": "radar", "prompt_root": "house",
                             "prompt_overrides": {}, "branding": {}} | change  # fmt: skip
    errors = publisher_errors(Publisher(**kw))
    assert len(errors) == 1 and needle in errors[0], errors


# --- the set, against the other contributions ------------------------------------------------------


def test_references_that_resolve_hold(tmp_path: Path) -> None:
    root = _root(tmp_path, "x.levels", "x.levels-short")
    p = _pub(prompt_overrides={"x.levels": "x.levels-short"}, source_binding="meter")
    assert publisher_errors_across([p], {"house": root}, ["meter"]) == []


def test_each_unresolved_reference_is_named(tmp_path: Path) -> None:
    root = _root(tmp_path, "x.levels")
    nowhere = _pub(prompt_root="elsewhere")
    assert publisher_errors_across([nowhere], {"house": root}, []) == [
        "publisher 'radar': prompt_root 'elsewhere' is no prompt-pack contribution"]  # fmt: skip
    bad = _pub(prompt_overrides={"x.levels": "x.gone"}, source_binding="feed")
    assert publisher_errors_across([bad], {"house": root}, ["meter"]) == [
        "publisher 'radar': prompt_overrides names pack 'x.gone', which 'house' does not ship",
        "publisher 'radar': source_binding 'feed' is no declared source kind",
    ]


@pytest.mark.parametrize(("a", "b"), [("radar", "radar"), ("radar", "radar.deep"), ("house.a", "house")])
def test_colliding_voice_prefixes_are_refused(tmp_path: Path, a: str, b: str) -> None:
    root = _root(tmp_path)
    errors = publisher_errors_across([_pub("one", a), _pub("two", b)], {"house": root}, [])
    assert errors == [f"publishers 'one' and 'two': voice prefixes {a!r} and {b!r} collide"]


def test_prefixes_that_only_share_letters_do_not_collide(tmp_path: Path) -> None:
    pubs = [_pub("one", "radar"), _pub("two", "radar-two"), _pub("three", "house.radar")]
    assert publisher_errors_across(pubs, {"house": _root(tmp_path)}, []) == []


def test_owner_of_maps_a_voice_to_its_publisher() -> None:
    one, two = _pub("one", "radar"), _pub("two", "house.notes")
    assert owner_of([one, two], "radar.alice") is one
    assert owner_of({"one": one, "two": two, "x": object()}, "house.notes.bob") is two
    assert owner_of([one, two], "radar") is None  # the prefix alone is no voice
    assert owner_of([one, two], "radar-two.alice") is None


# --- check ------------------------------------------------------------------------------------------


def test_check_holds_a_publisher_with_its_prompt_root_and_source(tmp_path: Path) -> None:
    root = _root(tmp_path, "x.levels")
    kind = plugins.SourceKind("meter", domain.MeterAttributes, transport="api", normalize=domain.normalize_meter)
    p = _pub(prompt_overrides={"x.levels": "x.levels"}, source_binding="meter")
    held = check(report({(PUBLISHER, "radar"): p, (PP, "house"): plugins.PromptPacks("house", root),
                         (plugins.SOURCE_KIND, "meter"): kind}))  # fmt: skip
    assert held[PUBLISHER] == {"radar": p}


def test_check_refuses_a_misnamed_or_malformed_publisher(tmp_path: Path) -> None:
    pp = plugins.PromptPacks("house", _root(tmp_path))
    with pytest.raises(ContentRegistryError, match=r"content_publisher/other \(pack 'house-pack'\): names publisher"):
        check(report({(PUBLISHER, "other"): _pub(), (PP, "house"): pp}))
    with pytest.raises(ContentRegistryError, match="voice_prefix 'Bad'"):
        check(report({(PUBLISHER, "radar"): _pub(prefix="Bad"), (PP, "house"): pp}))
    with pytest.raises(ContentRegistryError, match=r"a str, not a Publisher"):
        check(report({(PUBLISHER, "radar"): "radar", (PP, "house"): pp}))


def test_check_refuses_a_dangling_reference_naming_the_packs() -> None:
    with pytest.raises(
        ContentRegistryError,
        match=re.escape(
            "content_publisher (packs ['house-pack']): publisher 'radar': prompt_root 'house' is no prompt-pack"
        ),
    ):
        check(report({(PUBLISHER, "radar"): _pub()}))


def test_two_packs_with_colliding_prefixes_are_refused_at_boot(tmp_path: Path) -> None:
    pp = plugins.PromptPacks("house", _root(tmp_path))
    ka, kb, kp = (PUBLISHER, "one"), (PUBLISHER, "two"), (PP, "house")
    pin = {CONTRACT_ID: CONTENT_CONTRACT}
    two = Report({ka: _pub("one", "notes"), kb: _pub("two", "notes.deep"), kp: pp},
                 {ka: "radar", kb: "house", kp: "house"}, {"radar": pin, "house": pin})  # fmt: skip
    with pytest.raises(ContentRegistryError, match=re.escape("(packs ['house', 'radar'])")):
        check(two)


def test_two_packs_publish_side_by_side_as_data_only(tmp_path: Path) -> None:
    """A second publisher from a second pack is configuration: no code here names either."""
    pp = plugins.PromptPacks("house", _root(tmp_path))
    ka, kb, kp = (PUBLISHER, "one"), (PUBLISHER, "two"), (PP, "house")
    pin = {CONTRACT_ID: CONTENT_CONTRACT}
    two = Report({ka: _pub("one", "notes"), kb: _pub("two", "digest"), kp: pp},
                 {ka: "radar", kb: "house", kp: "house"}, {"radar": pin, "house": pin})  # fmt: skip
    assert sorted(check(two)[PUBLISHER]) == ["one", "two"]


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(PUBLISHER, "radar"): _pub()}, pin=ContractVersion(1, 7))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.8; the pack pins 1.7")):
        check(old)


def test_the_module_says_what_it_exports() -> None:
    assert set(publishers.__all__) == {
        "PUBLISHER", "Publisher", "owner_of", "publisher_errors", "publisher_errors_across"}  # fmt: skip
