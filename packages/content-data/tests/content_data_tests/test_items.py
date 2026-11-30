"""content_item_reader (content 1.13): a pack's read of its STORED items as data. Every refusal the
kind names is planted and seen, one source claimed by two readers is refused across packs, and the
host's lookups (`reader_for`, `sources_read`) answer an unknown source as unknown, never as empty.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest

from content_data import items
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, check
from content_data.items import ITEM_READER, ItemReader, ItemRow, reader_errors, reader_errors_across, reader_for
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion

_ROW = ItemRow("n-1", datetime(2026, 11, 12, 18, 0, tzinfo=UTC), "a synthetic note")


async def _read(source: str, *, subject: Any, limit: int, ports: Any) -> tuple[ItemRow, ...]:
    return (_ROW,)[:limit]


def test_a_well_formed_reader_has_no_errors() -> None:
    assert reader_errors(ItemReader("notes", ("notes", "notes_daily"), _read)) == []


@pytest.mark.parametrize(
    ("r", "why"),
    [
        (ItemReader("Bad Name", ("notes",), _read), "is not a slug"),
        (ItemReader("r", (), _read), "declares no sources"),
        (ItemReader("r", ["notes"], _read), "declares no sources"),
        (ItemReader("r", ("No Such",), _read), "are not source ids"),
        (ItemReader("r", ("notes", "notes"), _read), "declares a source twice"),
        (ItemReader("r", ("notes",), "read"), "items is not callable"),
    ],
)
def test_every_refusal_the_kind_names(r: ItemReader, why: str) -> None:
    assert any(why in e for e in reader_errors(r)), reader_errors(r)


def test_one_source_claimed_twice_is_named() -> None:
    a, b = ItemReader("a", ("notes",), _read), ItemReader("b", ("notes", "logs"), _read)
    assert reader_errors_across([a, b]) == ["readers 'a' and 'b' both claim source 'notes'"]
    assert reader_errors_across([a, ItemReader("c", ("logs",), _read)]) == []


def test_the_host_lookups() -> None:
    held = {"a": ItemReader("a", ("notes",), _read), "b": ItemReader("b", ("logs", "logs_daily"), _read)}
    assert reader_for(held, "logs_daily") is held["b"]
    assert reader_for(held, "no_such") is None  # unknown, not empty: the host answers 404
    assert items.sources_read(held) == ("notes", "logs", "logs_daily")
    assert items.sources_read([object()]) == ()  # a non-reader is skipped, never mistaken for one


async def test_the_read_is_the_packs_own() -> None:
    r = ItemReader("notes", ("notes",), _read)
    assert await r.items("notes", subject=None, limit=5, ports=None) == (_ROW,)
    assert await r.items("notes", subject="X", limit=0, ports=None) == ()


def test_check_holds_the_contribution_to_its_key_and_its_rules() -> None:
    ok = ItemReader("notes", ("notes",), _read)
    assert list(check(report({(ITEM_READER, "notes"): ok}))[ITEM_READER]) == ["notes"]
    with pytest.raises(ContentRegistryError, match="names reader 'notes'"):
        check(report({(ITEM_READER, "other"): ok}))
    with pytest.raises(ContentRegistryError, match="declares no sources"):
        check(report({(ITEM_READER, "r"): ItemReader("r", (), _read)}))
    with pytest.raises(ContentRegistryError, match="a str, not a ItemReader"):
        check(report({(ITEM_READER, "r"): "r"}))


def test_two_packs_claiming_one_source_are_refused_at_boot() -> None:
    contributions = {
        (ITEM_READER, "a"): ItemReader("a", ("notes",), _read),
        (ITEM_READER, "b"): ItemReader("b", ("notes",), _read),
    }
    owner = {(ITEM_READER, "a"): "pack-one", (ITEM_READER, "b"): "pack-two"}
    pins = {p: {CONTRACT_ID: CONTENT_CONTRACT} for p in ("pack-one", "pack-two")}
    with pytest.raises(ContentRegistryError, match=re.escape("(packs ['pack-one', 'pack-two'])")):
        check(Report(contributions, owner, pins))


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(ITEM_READER, "r"): ItemReader("r", ("notes",), _read)}, pin=ContractVersion(1, 12))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.13; the pack pins 1.12")):
        check(old)
    assert ContractVersion(1, 13) <= CONTENT_CONTRACT


def test_the_module_says_what_it_exports() -> None:
    assert set(items.__all__) == {
        "ITEM_READER", "ItemReader", "ItemRow", "reader_errors", "reader_errors_across", "reader_for", "sources_read",
    }  # fmt: skip
