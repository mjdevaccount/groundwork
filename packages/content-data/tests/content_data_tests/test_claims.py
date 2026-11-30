"""The claim writer (`content_data.claims`) and its kind: every refusal FIRES by name and an
admissible draft is WRITTEN (both directions), a re-read counts as dup, a refusal marks the unit
degraded, and `check` holds a `ClaimProducer` to its kind and to the 1.1 pin."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from content_data import claims, observe
from content_data.claims import ClaimBatch, ClaimDraft, ClaimProducer, Evidence, Window, write_claims
from content_data.contract import check
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import report
from pack_contracts.contract import ContractVersion

T0 = datetime(2026, 1, 5, 15, 0, tzinfo=UTC)


async def _no_claims(window: Window, *, ports: Any) -> ClaimBatch:
    return ClaimBatch(rows=0, drafts=(), counts={})


def _producer(**over: Any) -> ClaimProducer:
    fields: dict[str, Any] = {"name": "meter_calls", "voice_prefix": "house", "kinds": ("direction",),
                              "claims": _no_claims}  # fmt: skip
    return ClaimProducer(**(fields | over))


def _draft(**over: Any) -> ClaimDraft:
    fields: dict[str, Any] = {
        "author": "house.reader.1d", "subject": "meter-1", "kind": "direction", "asserted_at": T0,
        "horizon": timedelta(days=1), "key": "item-7:0", "statement": "reader leaned up on meter-1",
        "evidence": (Evidence("notices", "item-7", "usage will climb"),), "value_text": "up",
    }  # fmt: skip
    return ClaimDraft(**(fields | over))


class _Store:
    def __init__(self) -> None:
        self.keys: set[tuple[str, str, str, str]] = set()

    async def write(self, d: ClaimDraft) -> bool:
        k = (d.author, d.subject, d.kind, d.key)
        if k in self.keys:
            return False
        self.keys.add(k)
        return True


class _Sink:
    def __init__(self) -> None:
        self.marks: list[str] = []
        self.notes: list[dict[str, Any]] = []

    def degraded(self, reason: str) -> bool:
        self.marks.append(reason)
        return True

    def note(self, **attrs: Any) -> bool:
        self.notes.append(attrs)
        return True


@pytest.fixture
def sink() -> Iterator[_Sink]:
    s = _Sink()
    prev = observe.install(s)
    yield s
    observe.install(prev)


# --- voices and windows ---------------------------------------------------------------------------


def test_voice_id_slugs_every_part_and_names_the_empty_one() -> None:
    assert claims.voice_id("house", "Model 9B!", None, "3d") == "house.model-9b.unknown.3d"
    assert claims.voice_slug("") == "unknown"
    assert claims.valid_prefix("house.sub") and not claims.valid_prefix("House") and not claims.valid_prefix("a..b")


def test_window_is_aware_and_ordered_and_nightly_reaches_back_two_weeks() -> None:
    w = Window.nightly(T0)
    assert w.until - w.since == claims.NIGHTLY_WINDOW == timedelta(days=14)
    with pytest.raises(ValueError, match="aware"):
        Window(datetime(2026, 1, 1), datetime(2026, 1, 2))  # noqa: DTZ001 - the naive case is the point
    with pytest.raises(ValueError, match="after since"):
        Window(T0, T0)


# --- the writer: both directions ------------------------------------------------------------------


async def test_an_admissible_batch_is_written_once_and_a_reread_is_all_dup(sink: _Sink) -> None:
    store, p = _Store(), _producer()
    batch = ClaimBatch(rows=3, drafts=(_draft(), _draft(key="item-8:0")), counts={"abstain_neutral": 1})
    first = await write_claims(p, batch, write=store.write)
    assert (first.claims, first.written, first.dup, first.refused) == (2, 2, 0, {})
    again = await write_claims(p, batch, write=store.write)
    assert (again.written, again.dup) == (0, 2)
    assert again.as_dict() == {"rows": 3, "claims": 2, "written": 0, "dup": 2, "abstain_neutral": 1,
                               "voices": ["house.reader.1d"]}  # fmt: skip
    assert sink.marks == []
    assert sink.notes[-1] == {"claims_meter_calls": again.as_dict()}


@pytest.mark.parametrize(
    ("reason", "over"),
    [
        ("no_evidence", {"evidence": ()}),
        ("no_evidence", {"evidence": (Evidence("notices", "item-7", "  "),)}),
        ("no_evidence", {"evidence": (Evidence("notices", "", "q"),)}),
        ("undeclared_kind", {"kind": "level"}),
        ("foreign_voice", {"author": "other.reader.1d"}),
        ("foreign_voice", {"author": "house"}),
        ("foreign_voice", {"author": "house.Reader"}),
        ("naive_time", {"asserted_at": datetime(2026, 1, 5)}),  # noqa: DTZ001 - the naive case is the point
        ("incomplete", {"subject": ""}),
        ("incomplete", {"statement": " "}),
        ("incomplete", {"horizon": timedelta(0)}),
    ],
)
async def test_every_refusal_fires_by_name_and_marks_the_unit_degraded(
    sink: _Sink, reason: str, over: dict[str, Any]
) -> None:
    p = _producer()
    assert claims.refusal(p, _draft()) is None  # the base draft is admissible: the override is the cause
    store = _Store()
    run = await write_claims(p, ClaimBatch(rows=1, drafts=(_draft(**over),), counts={}), write=store.write)
    assert (run.claims, run.written, run.refused) == (0, 0, {reason: 1})
    assert run.as_dict()[f"refused_{reason}"] == 1
    assert store.keys == set()
    assert len(sink.marks) == 1 and "meter_calls" in sink.marks[0]


# --- declared abstentions (1.6) -------------------------------------------------------------------


async def test_declared_abstentions_split_out_and_the_flat_dict_keeps_its_keys(sink: _Sink) -> None:
    counts = {"abstain_neutral": 4, "flow_abstain_no_tape": 2, "items_read": 9}
    batch = ClaimBatch(rows=9, drafts=(_draft(),), counts=counts)
    old = await write_claims(_producer(), batch, write=_Store().write)
    new = await write_claims(_producer(abstains=("abstain_neutral", "flow_abstain_no_tape", "abstain_scale")),
                             batch, write=_Store().write)  # fmt: skip
    assert old.abstained == {} and old.counts == counts  # a producer that declares none: as before
    assert new.abstained == {"abstain_neutral": 4, "flow_abstain_no_tape": 2}  # a declared name never counted is absent
    assert new.counts == {"items_read": 9}
    assert new.as_dict() == old.as_dict()  # every reader of the flat summary sees the same keys
    assert sink.marks == []


async def test_an_undeclared_abstention_name_marks_the_run_degraded_and_writes_the_drafts(sink: _Sink) -> None:
    store = _Store()
    batch = ClaimBatch(rows=2, drafts=(_draft(),), counts={"abstain_neutral": 1, "abstain_renamed": 3, "read": 2})
    run = await write_claims(_producer(abstains=("abstain_neutral",)), batch, write=store.write)
    assert (run.written, run.abstained, run.counts) == (1, {"abstain_neutral": 1}, {"abstain_renamed": 3, "read": 2})
    assert len(sink.marks) == 1 and "abstain_renamed" in sink.marks[0] and "meter_calls" in sink.marks[0]


@pytest.mark.parametrize(
    ("name", "ok"),
    [("abstain_neutral", True), ("flow_abstain_no_tape", True), ("abstain", False), ("abstain_", False),
     ("Abstain_x", False), ("no_tape", False), ("abstained_x", False), ("abstain-x", False)],
)  # fmt: skip
def test_valid_abstain_is_snake_case_with_abstain_a_part(name: str, *, ok: bool) -> None:
    assert claims.valid_abstain(name) is ok


def test_parity_multiset_is_the_claim_identity_not_its_prose() -> None:
    a = [_draft(), _draft(statement="other words", key="k2")]
    assert claims.parity_multiset(a) == claims.parity_multiset([_draft(statement="x")] * 2)
    assert claims.parity_multiset(a) != claims.parity_multiset([_draft(), _draft(value_text="down")])


# --- the kind ------------------------------------------------------------------------------------


def test_check_holds_a_claim_producer_pinned_1_1() -> None:
    p = _producer()
    assert check(report({(claims.CLAIM_PRODUCER, "meter_calls"): p})) == {claims.CLAIM_PRODUCER: {"meter_calls": p}}


def test_a_pack_pinning_1_0_cannot_contribute_a_claim_producer() -> None:
    with pytest.raises(ContentRegistryError, match=r"arrived in 1\.1; the pack pins 1\.0"):
        check(report({(claims.CLAIM_PRODUCER, "meter_calls"): _producer()}, pin=ContractVersion(1, 0)))


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"name": "other"}, "names producer 'other'"),
        ({"voice_prefix": "House"}, "voice_prefix 'House'"),
        ({"kinds": ()}, "declares no claim kinds"),
        ({"claims": "not-callable"}, "claims is not callable"),
        ({"abstains": ("no_tape",)}, r"abstains \['no_tape'\] are not abstention names"),
        ({"abstains": (7,)}, r"abstains \[7\] are not abstention names"),
        ({"abstains": ("abstain_x", "abstain_x")}, "declares an abstention name twice"),
    ],
)
def test_check_refuses_a_malformed_producer_by_name(over: dict[str, Any], needle: str) -> None:
    key = r"content_claim_producer/meter_calls \(pack 'house-pack'\)"
    with pytest.raises(ContentRegistryError, match=rf"{key}: {needle}"):
        check(report({(claims.CLAIM_PRODUCER, "meter_calls"): _producer(**over)}))


def test_check_refuses_a_non_producer() -> None:
    with pytest.raises(ContentRegistryError, match="not a ClaimProducer"):
        check(report({(claims.CLAIM_PRODUCER, "x"): dataclasses.replace(_draft())}))
