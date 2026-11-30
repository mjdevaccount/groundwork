"""content_data.loops (content 1.7): a learning loop declared as data, as a contribution."""

from __future__ import annotations

import dataclasses
import re

import pytest

from content_data import loops
from content_data.contract import CONTENT_CONTRACT, CONTRACT_ID, check
from content_data.loops import (
    DEFAULT_WINDOW_H,
    LEARNING_LOOP,
    MAX_WINDOW_H,
    STAGES,
    LoopSpec,
    Slot,
    loop_errors,
)
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion


def _full(loop_id: str = "radar-hits", **kw: object) -> LoopSpec:
    base: dict[str, object] = {
        "id": loop_id,
        "title": "radar hit rate",
        "domain": "radar",
        "status": "closed",
        "predict": Slot("radar.picks", "radar.picks", "created_at", trigger="flow:radar_pick"),
        "resolve": Slot("radar.grade", "radar.grades", "graded_at", trigger="daemon:radar.grade"),
        "score": Slot("radar.score", "radar.scores", "scored_at", trigger="job:radar_score"),
        "consume": Slot("radar.weight_flag"),
        "surface": Slot("/radar/hits", trigger="ui"),
    }
    base.update(kw)
    return LoopSpec(**base)


# --- Slot --------------------------------------------------------------------------------------------


def test_a_slot_counts_only_with_a_table_and_a_column() -> None:
    assert Slot("m", "s.t", "ts").countable and not Slot("m").countable
    with pytest.raises(ValueError, match="come together"):
        Slot("m", "s.t")
    with pytest.raises(ValueError, match="come together"):
        Slot("m", ts_col="ts")
    with pytest.raises(ValueError, match=r"must be schema.table"):
        Slot("m", "nodot", "ts")
    with pytest.raises(ValueError, match="is not an identifier"):
        Slot("m", "s.t", "bad col")


@pytest.mark.parametrize(
    ("trigger", "name"),
    [
        ("flow:resolve_due (5m)", "resolve_due"),
        ("daemon:feature.action", "feature.action"),
        ("job:replay nightly", "replay"),
        ("flow:", None),
        ("ui", None),
        ("manual", None),
        (None, None),
    ],
)
def test_work_name_comes_from_a_scheduled_trigger_only(trigger: str | None, name: str | None) -> None:
    assert Slot("m", trigger=trigger).work_name == name


def test_on_demand_stages_are_the_unscheduled_ones() -> None:
    assert Slot("m", trigger="manual").on_demand and Slot("m", trigger="On-demand: ask").on_demand
    assert not Slot("m", trigger="flow:x").on_demand and not Slot("m").on_demand


# --- LoopSpec ----------------------------------------------------------------------------------------


def test_a_closed_loop_holds_and_is_a_contribution() -> None:
    spec = _full()
    assert spec.kind == LEARNING_LOOP and spec.name == "radar-hits" and loop_errors(spec) == []
    assert spec.missing() == [] and spec.probed()
    assert spec.claimed_tables() == {"radar.picks", "radar.grades", "radar.scores"}
    assert _full(tables=("radar.extra",)).claimed_tables() >= {"radar.extra"}


@pytest.mark.parametrize(
    ("kw", "needle"),
    [
        ({"id": "No"}, "kebab-case"),
        ({"status": "great"}, "not in"),
        ({"domain": ""}, "is not a slug"),
        ({"domain": "Has Space"}, "is not a slug"),
        ({"surface": None}, "needs every slot"),
        ({"status": "operator_only", "consume": None}, "needs every slot"),
        ({"status": "learned_not_applied", "consume": None}, "learned_not_applied needs"),
        ({"status": "half", "resolve": None}, "must say in `notes`"),
        ({"tables": ("bad",)}, "must be schema.table"),
    ],
)
def test_construction_refuses_each_malformed_spec(kw: dict[str, object], needle: str) -> None:
    with pytest.raises(ValueError, match=re.escape(needle)):
        _full(**kw)


def test_a_half_loop_names_what_it_lacks_and_is_not_probed_when_retired() -> None:
    half = _full(status="half", resolve=None, score=None, notes="no grader yet")
    assert half.missing() == ["resolve", "score"] and not half.probed()
    assert _full(status="retired").probed() is False
    assert _full(status="learned_not_applied").probed()


def test_slot_reads_a_stage_and_refuses_another_word() -> None:
    spec = _full()
    assert [spec.slot(s) is not None for s in STAGES] == [True] * 5
    with pytest.raises(ValueError, match="stage 'grade'"):
        spec.slot("grade")


@pytest.mark.parametrize(
    ("cadence", "paced", "floor", "want"),
    [
        (None, False, None, DEFAULT_WINDOW_H),
        (2.0, False, None, DEFAULT_WINDOW_H),  # 3x2 under the default: clamped up
        (12.0, False, None, 36.0),
        (100.0, False, None, MAX_WINDOW_H),  # clamped down
        (2.0, True, None, DEFAULT_WINDOW_H),  # no floor from the host: the base window
        (2.0, True, 70.0, 70.0),  # a weekend: widened to the host's floor
        (12.0, True, 10.0, 36.0),  # a floor under the base never narrows it
        (2.0, True, 1000.0, MAX_WINDOW_H),
        (2.0, False, 70.0, DEFAULT_WINDOW_H),  # not session-paced: the floor is ignored
    ],
)
def test_window_is_three_cadences_clamped_and_widened_to_the_hosts_floor(
    cadence: float | None, paced: bool, floor: float | None, want: float
) -> None:
    assert _full(cadence_h=cadence, session_paced=paced).window_h(floor) == want


def test_loop_errors_holds_what_construction_cannot() -> None:
    bad = dataclasses.replace(_full(), title=" ")
    assert any("title is empty" in e for e in loop_errors(bad))
    object.__setattr__(bad, "resolve", "not a slot")
    object.__setattr__(bad, "predict", 3)
    object.__setattr__(bad, "kind", "content_other")
    errs = loop_errors(bad)
    assert any("resolve is a str" in e for e in errs) and any("predict is a int" in e for e in errs)
    assert any("is not 'content_learning_loop'" in e for e in errs)


def test_a_host_subclass_is_still_the_kind() -> None:
    """The host narrows `domain` to its own list by subclassing; the contract holds the subclass."""

    @dataclasses.dataclass(frozen=True)
    class HostLoop(LoopSpec):
        def __post_init__(self) -> None:
            super().__post_init__()
            if self.domain not in ("radar",):
                raise ValueError(f"domain {self.domain!r} unknown to this host")

    spec = HostLoop(**{f.name: getattr(_full(), f.name) for f in dataclasses.fields(LoopSpec)})
    assert check(report({(LEARNING_LOOP, "radar-hits"): spec}))[LEARNING_LOOP] == {"radar-hits": spec}
    with pytest.raises(ValueError, match="unknown to this host"):
        dataclasses.replace(spec, domain="other")


# --- check -------------------------------------------------------------------------------------------


def test_check_holds_a_contribution_to_the_kind() -> None:
    ok = _full()
    assert check(report({(LEARNING_LOOP, "radar-hits"): ok}))[LEARNING_LOOP] == {"radar-hits": ok}
    with pytest.raises(ContentRegistryError, match=r"content_learning_loop/other \(pack 'house-pack'\): names loop"):
        check(report({(LEARNING_LOOP, "other"): ok}))
    with pytest.raises(ContentRegistryError, match="title is empty"):
        check(report({(LEARNING_LOOP, "radar-hits"): dataclasses.replace(ok, title="")}))
    with pytest.raises(ContentRegistryError, match=r"a str, not a LoopSpec"):
        check(report({(LEARNING_LOOP, "radar-hits"): "radar-hits"}))


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(LEARNING_LOOP, "radar-hits"): _full()}, pin=ContractVersion(1, 6))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.7; the pack pins 1.6")):
        check(old)


def test_two_packs_contribute_their_own_loops() -> None:
    """A second loop from a second pack is data only: no code here names either."""
    ka, kb = (LEARNING_LOOP, "radar-hits"), (LEARNING_LOOP, "house-reads")
    pin = {CONTRACT_ID: CONTENT_CONTRACT}
    two = Report({ka: _full(), kb: _full("house-reads", domain="house")},
                 {ka: "radar", kb: "house"}, {"radar": pin, "house": pin})  # fmt: skip
    assert sorted(check(two)[LEARNING_LOOP]) == ["house-reads", "radar-hits"]


def test_the_module_says_what_it_exports() -> None:
    assert set(loops.__all__) == {
        "DEFAULT_WINDOW_H",
        "LEARNING_LOOP",
        "MAX_WINDOW_H",
        "PROBED_STATUSES",
        "STAGES",
        "STATUSES",
        "LoopSpec",
        "Slot",
        "loop_errors",
    }
