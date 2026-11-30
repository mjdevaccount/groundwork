"""content_item_filter (content 1.12): a pack's item-quality rule as data. Every refusal the kind names
is planted and seen; `apply`'s order (cleans, then refusals, first refusal wins) and its contract
errors are pinned; and the conformance kit runs the same `apply` over the synthetic domain.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from llm_ports.provenance import ContentItem, DataClass

from content_data import filters
from content_data.contract import CONTENT_CONTRACT, check
from content_data.filters import ITEM_FILTER, ItemFilter, apply, filter_errors
from content_data.registry.loader import ContentRegistryError
from content_data.testing import assert_conformant, conformance
from content_data_tests.synthetic import domain
from content_data_tests.synthetic.report import report
from pack_contracts.contract import ContractVersion

DC = DataClass("public")


def _item(body: str = "a body", source: str = "notices") -> ContentItem:
    return ContentItem(kind=source, id="i1", data_class=DC, body=body, uses=(source,))


def _strip(item: ContentItem) -> ContentItem:
    return dataclasses.replace(item, body=item.body.replace("[footer]", "").strip())


def _pointer(item: ContentItem, raw: Any) -> str | None:
    return "pointer_only" if item.body.startswith("see:") else None


def test_a_well_formed_filter_has_no_errors() -> None:
    assert filter_errors(ItemFilter("pointer", ("notices",), ("pointer_only",), refuse=_pointer)) == []
    assert filter_errors(ItemFilter("footer", ("notices", "meter_kwh"), clean=_strip)) == []


@pytest.mark.parametrize(
    ("f", "why"),
    [
        (ItemFilter("Bad Name", ("notices",), clean=_strip), "is not a slug"),
        (ItemFilter("f", (), clean=_strip), "sources must be a non-empty tuple"),
        (ItemFilter("f", ["notices"], clean=_strip), "sources must be a non-empty tuple"),
        (ItemFilter("f", ("No Such",), clean=_strip), "source 'No Such' is not a slug"),
        (ItemFilter("f", ("notices",)), "neither refuse nor clean"),
        (ItemFilter("f", ("notices",), refuse=_pointer), "no reasons are declared"),
        (ItemFilter("f", ("notices",), ("Bad-Reason",), refuse=_pointer), "reason 'Bad-Reason' is not a slug"),
        (ItemFilter("f", ("notices",), clean="strip"), "clean is not callable"),
    ],
)
def test_every_refusal_the_kind_names(f: ItemFilter, why: str) -> None:
    assert any(why in e for e in filter_errors(f)), filter_errors(f)


def test_apply_cleans_then_refuses_and_skips_other_sources() -> None:
    rules = [
        ItemFilter("pointer", ("notices",), ("pointer_only",), refuse=_pointer),
        ItemFilter("footer", ("notices",), clean=_strip),
        ItemFilter("elsewhere", ("meter_kwh",), ("never",), refuse=lambda i, r: "never"),
    ]
    kept = apply(_item("a real notice [footer]"), {}, rules)
    assert kept.item is not None and kept.item.body == "a real notice" and kept.errors == ()
    refused = apply(_item("see: the other post [footer]"), {}, rules)
    assert (refused.item, refused.by, refused.reason) == (None, "pointer", "pointer_only")
    assert apply(_item("x", source="other"), {}, rules).item == _item("x", source="other")


def test_the_raw_record_reaches_refuse() -> None:
    by_subject = ItemFilter(
        "digest", ("notices",), ("digest",), refuse=lambda i, raw: "digest" if raw.get("subject") == "Digest" else None
    )
    assert apply(_item(), {"subject": "Digest"}, [by_subject]).reason == "digest"
    assert apply(_item(), {"subject": "Lift"}, [by_subject]).item is not None


def test_an_undeclared_reason_or_a_wide_clean_is_an_error_and_keeps_the_item() -> None:
    loose = ItemFilter("loose", ("notices",), ("declared",), refuse=lambda i, r: "other")
    wide = ItemFilter("wide", ("notices",), clean=lambda i: dataclasses.replace(i, id="changed"))
    got = apply(_item(), {}, [wide, loose])
    assert got.item == _item()
    assert got.errors == ("wide: clean changed more than the body", "loose: refused with undeclared reason 'other'")


def test_check_holds_the_contribution_to_its_key_and_its_rules() -> None:
    ok = ItemFilter("pointer", ("notices",), ("pointer_only",), refuse=_pointer)
    assert list(check(report({(ITEM_FILTER, "pointer"): ok}))[ITEM_FILTER]) == ["pointer"]
    with pytest.raises(ContentRegistryError, match="names filter 'pointer'"):
        check(report({(ITEM_FILTER, "other"): ok}))
    with pytest.raises(ContentRegistryError, match="neither refuse nor clean"):
        check(report({(ITEM_FILTER, "f"): ItemFilter("f", ("notices",))}))
    with pytest.raises(ContentRegistryError, match="a str, not a ItemFilter"):
        check(report({(ITEM_FILTER, "f"): "f"}))


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(ITEM_FILTER, "f"): ItemFilter("f", ("notices",), clean=_strip)}, pin=ContractVersion(1, 11))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.12; the pack pins 1.11")):
        check(old)
    assert ContractVersion(1, 12) <= CONTENT_CONTRACT


def test_the_kit_runs_the_filters_over_the_fixtures(tmp_path: Path) -> None:
    loaded = domain.load()
    assert_conformant(loaded, domain.FIXTURES, [ItemFilter("footer", ("notices",), clean=_strip)])
    # a filter naming a source the registry does not declare is a finding
    ghost = ItemFilter("ghost", ("no_such_source",), clean=_strip)
    assert conformance(loaded, domain.FIXTURES, [ghost]) == [
        "ghost: item filter names 'no_such_source', not a live source of this registry"
    ]
    # a REFUSED fixture is not a finding; a broken rule on a fixture is
    fx = tmp_path / "fixtures"
    shutil.copytree(domain.FIXTURES, fx)
    rec = {"id": "synthetic-notice-0002", "as_of": "2026-11-12T18:00:00+00:00", "body": "see: SYNTHETIC pointer"}
    (fx / "notices" / "pointer.json").write_text(json.dumps([rec]), encoding="utf-8")
    pointer = ItemFilter("pointer", ("notices",), ("pointer_only",), refuse=_pointer)
    assert conformance(loaded, fx, [pointer]) == []
    loose = ItemFilter("loose", ("notices",), ("declared",), refuse=lambda i, r: "other")
    assert conformance(loaded, fx, [loose]) == [
        "notices: landed_row.json: filter loose: refused with undeclared reason 'other'",
        "notices: pointer.json: filter loose: refused with undeclared reason 'other'",
    ]


def test_the_module_says_what_it_exports() -> None:
    assert set(filters.__all__) == {"ITEM_FILTER", "FilterVerdict", "ItemFilter", "apply", "filter_errors"}
