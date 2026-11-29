"""The entity resolver (`content_data.entities`) and its kind: the dispatcher finds the ONE resolver
per axis and turns every way a resolver can misbehave into a counted refusal (no resolver, a raise,
an undeclared reason, a bad answer), `parity` never counts a blind row as equal, and `check` holds an
`EntityResolver` to its kind, to the 1.3 pin, and refuses two resolvers on one axis across packs."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from content_data import observe
from content_data.contract import check
from content_data.entities import (
    BAD_ANSWER,
    ENTITY_RESOLVER,
    NO_RESOLVER,
    RESOLVED,
    RESOLVER_ERROR,
    UNDECLARED,
    Entity,
    EntityIndex,
    EntityOverlap,
    EntityResolver,
    Refused,
    parity,
    resolve_entity,
    tally,
)
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion

CATALOGUE = {"WIDGET-9": "Widget nine", "GADGET": None}


def _place(mention: str, *, context: Mapping[str, Any], as_of: datetime | None) -> Entity | Refused:
    key = mention.strip().upper()
    if not key:
        return Refused("product", "empty")
    names = context.get("catalogue", CATALOGUE)
    if key not in names:
        return Refused("product", "unknown")
    return Entity("product", key, names[key])


def _boom(mention: str, *, context: Mapping[str, Any], as_of: datetime | None) -> Entity | Refused:
    raise RuntimeError("catalogue read failed")


def _resolver(**over: Any) -> EntityResolver:
    fields: dict[str, Any] = {"name": "products", "axis": "product", "reasons": ("empty", "unknown"),
                              "resolve": _place}  # fmt: skip
    return EntityResolver(**(fields | over))


class _Sink:
    def __init__(self) -> None:
        self.marks: list[str] = []

    def degraded(self, reason: str) -> bool:
        self.marks.append(reason)
        return True

    def note(self, **attrs: Any) -> bool:
        return True


@pytest.fixture
def sink() -> Iterator[_Sink]:
    s = _Sink()
    prev = observe.install(s)
    yield s
    observe.install(prev)


# --- the dispatcher: one resolver per axis ----------------------------------------------------------


def test_the_one_resolver_for_the_axis_places_the_mention(sink: _Sink) -> None:
    index = EntityIndex([_resolver()])
    assert resolve_entity(index, "product", " widget-9 ") == Entity("product", "WIDGET-9", "Widget nine")
    assert resolve_entity(index, "product", "sprocket") == Refused("product", "unknown")
    assert sink.marks == []


def test_context_is_the_resolvers_only_knowledge(sink: _Sink) -> None:
    index = EntityIndex([_resolver()])
    assert resolve_entity(index, "product", "sprocket", context={"catalogue": {"SPROCKET": None}}) == Entity(
        "product", "SPROCKET"
    )


def test_an_unknown_axis_is_refused_by_name_and_degrades(sink: _Sink) -> None:
    assert resolve_entity(EntityIndex([_resolver()]), "place", "Lisbon") == Refused("place", NO_RESOLVER)
    assert sink.marks == ["no entity resolver for axis 'place'"]


def test_a_resolver_that_raises_is_a_counted_refusal_never_a_guess(sink: _Sink) -> None:
    assert resolve_entity(EntityIndex([_resolver(resolve=_boom)]), "product", "gadget") == Refused(
        "product", RESOLVER_ERROR
    )
    assert sink.marks == ["entity resolver products on 'gadget': RuntimeError: catalogue read failed"]


def test_a_reason_the_resolver_never_declared_is_refused_as_undeclared(sink: _Sink) -> None:
    index = EntityIndex([_resolver(reasons=("empty",))])
    assert resolve_entity(index, "product", "sprocket") == Refused("product", UNDECLARED)
    assert sink.marks == ["entity resolver products: undeclared reason 'unknown' for 'sprocket'"]


@pytest.mark.parametrize(
    "answer",
    [Entity("place", "LISBON"), Entity("product", ""), Refused("place", "empty"), "WIDGET-9", None],
    ids=["other-axis", "empty-key", "refused-other-axis", "a-string", "none"],
)
def test_an_answer_off_its_axis_or_shape_is_a_bad_answer(sink: _Sink, answer: object) -> None:
    index = EntityIndex([_resolver(resolve=lambda m, *, context, as_of: answer)])
    assert resolve_entity(index, "product", "gadget") == Refused("product", BAD_ANSWER)
    assert len(sink.marks) == 1


def test_as_of_must_be_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        resolve_entity(EntityIndex([_resolver()]), "product", "gadget", as_of=datetime(2026, 1, 9))  # noqa: DTZ001
    assert resolve_entity(EntityIndex([_resolver()]), "product", "gadget", as_of=datetime(2026, 1, 9, tzinfo=UTC))


def test_two_resolvers_on_one_axis_are_refused_whatever_the_order() -> None:
    with pytest.raises(EntityOverlap, match="both resolve axis 'product'"):
        EntityIndex([_resolver(), _resolver(name="other")])
    with pytest.raises(EntityOverlap):
        EntityIndex([_resolver(name="other"), _resolver()])
    index = EntityIndex([_resolver(), _resolver(name="places", axis="place")])
    assert index.axes == {"product", "place"}
    assert index.find("place").name == "places"  # type: ignore[union-attr]


def test_tally_counts_resolved_and_each_refusal_by_name() -> None:
    answers = [Entity("product", "A"), Entity("product", "B"), Refused("product", "unknown"),
               Refused("product", "empty")]  # fmt: skip
    assert tally(answers) == {RESOLVED: 2, "unknown": 1, "empty": 1}


# --- parity: old path vs new, mention by mention ----------------------------------------------------

A, B = Entity("product", "A"), Entity("product", "B")
UNK, EMPTY = Refused("product", "unknown"), Refused("product", "empty")


def test_parity_is_green_only_when_every_pair_is_compared_and_equal() -> None:
    got = parity([(A, A), (UNK, UNK)])
    assert got["green"] and (got["n"], got["equal"]) == (2, 2)
    assert got["old"] == got["new"] == {RESOLVED: 1, "unknown": 1}


@pytest.mark.parametrize(
    ("pair", "count"),
    [((A, B), "key_diff"), ((A, UNK), "new_refusal"), ((UNK, A), "new_accept"), ((UNK, EMPTY), "reason_diff")],
)
def test_parity_names_each_way_two_paths_differ(pair: tuple[Entity | Refused, Entity | Refused], count: str) -> None:
    got = parity([(A, A), pair])
    assert got[count] == 1 and not got["green"]


@pytest.mark.parametrize("pair", [(None, A), (A, None), (None, None)], ids=["old-blind", "new-blind", "both-blind"])
def test_a_blind_row_is_never_equal_even_when_both_sides_failed(pair: tuple[Any, Any]) -> None:
    got = parity([(A, A), pair])
    assert got["blind"] == 1 and got["equal"] == 1 and not got["green"]


def test_an_empty_parity_is_not_green() -> None:
    assert parity([])["green"] is False


def test_the_host_may_map_an_old_paths_coarser_reasons() -> None:
    coarse = {"unknown": {"unknown", "empty"}}
    got = parity([(UNK, EMPTY)], same_reason=lambda old, new: new in coarse.get(old, {old}))
    assert got["green"] and got["reason_diff"] == 0


# --- the kind: check holds an EntityResolver --------------------------------------------------------


def test_check_holds_an_entity_resolver_pinned_1_3() -> None:
    r = _resolver()
    assert check(report({(ENTITY_RESOLVER, "products"): r})) == {ENTITY_RESOLVER: {"products": r}}


def test_a_pack_pinning_1_2_cannot_contribute_an_entity_resolver() -> None:
    with pytest.raises(ContentRegistryError, match=r"arrived in 1\.3; the pack pins 1\.2"):
        check(report({(ENTITY_RESOLVER, "products"): _resolver()}, pin=ContractVersion(1, 2)))


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"name": "else"}, "names entity resolver 'else'"),
        ({"axis": "Product Line"}, "axis 'Product Line' must be a [a-z0-9_-] slug"),
        ({"reasons": ()}, "a resolver that cannot refuse guesses"),
        ({"reasons": ("Not Found",)}, "must be one or more [a-z0-9_-] slugs"),
        ({"reasons": ("unknown", NO_RESOLVER)}, "reasons ['no_resolver'] are the dispatcher's own"),
        ({"resolve": "not-a-function"}, "resolve is not callable"),
    ],
)
def test_check_refuses_a_malformed_entity_resolver_by_name(over: dict[str, Any], needle: str) -> None:
    with pytest.raises(ContentRegistryError, match=r"content_entity_resolver/products \(pack 'house-pack'\)") as exc:
        check(report({(ENTITY_RESOLVER, "products"): _resolver(**over)}))
    assert needle in str(exc.value)


def test_check_refuses_two_entity_resolvers_on_one_axis_across_packs() -> None:
    contributions = {(ENTITY_RESOLVER, "products"): _resolver(), (ENTITY_RESOLVER, "other"): _resolver(name="other")}
    owner = {(ENTITY_RESOLVER, "products"): "pack-a", (ENTITY_RESOLVER, "other"): "pack-b"}
    pins = {p: {"content": ContractVersion(1, 3)} for p in ("pack-a", "pack-b")}
    with pytest.raises(ContentRegistryError, match=r"packs \['pack-a', 'pack-b'\]\): resolvers 'other' and 'products'"):
        check(Report(contributions, owner, pins))
