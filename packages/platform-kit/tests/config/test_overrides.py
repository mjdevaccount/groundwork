"""platform_kit.config.overrides, the pure half: the actor, the ledger watch, the live view and its
drift watch, the graded-row stamp and its watch. Every verdict fires both ways, and its sentence is
pinned: a consumer's alert matching on the text depends on it byte for byte."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from typing import Any

import pytest

from platform_kit.config.overrides import (
    UNATTRIBUTED_PREFIX,
    LedgerSpec,
    OverrideActor,
    domains_for,
    judge,
    judge_drift,
    judge_unstamped,
    listing,
    stamp,
    trigger_faults,
    view,
)
from platform_kit.watch.spec import Status

from .domains import CANARY, DOMAINS, Risk

SPEC = LedgerSpec(
    ledger="cfg.overrides",
    tables={"cfg.flags": (("flag",), ("enabled",)), "cfg.actions": (("feature", "action"), ("enabled", "lane"))},
    set_by_setting="app.set_by",
    reason_setting="app.reason",
)


def armed(spec: LedgerSpec = SPEC) -> list[dict[str, Any]]:
    return [
        {"tbl": t, "enabled": "O", "args": "\\000".join([",".join(k), *c]) + "\\000"}
        for t, (k, c) in spec.tables.items()
    ]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for e in ("T_RISK_LOSS_LIMIT_R", "T_RISK_HOST", "T_RISK_API_SECRET", "T_RISK_MAX_CARDS"):
        monkeypatch.delenv(e, raising=False)


# -- the actor -------------------------------------------------------------------------------------


def test_the_actor_refuses_the_unattributed_mark_and_blanks() -> None:
    assert OverrideActor.code("w", "r") == OverrideActor("code:w", "r")
    assert UNATTRIBUTED_PREFIX == "sql:"
    for bad in (("sql:app", "r"), ("", "r"), ("x", " ")):
        with pytest.raises(ValueError, match=r"set_by|actor"):
            OverrideActor(*bad)


def test_the_spec_refuses_a_name_it_would_interpolate() -> None:
    ok = {f.name: getattr(SPEC, f.name) for f in dataclasses.fields(SPEC)}
    for field, bad in (
        ("ledger", "Cfg.Overrides"),
        ("ledger", "overrides"),
        ("tables", {}),
        ("tables", {"cfg.flags": (("flag",), ("enabled; drop",))}),
        ("tables", {"cfg.flags": ((), ("enabled",))}),
        ("tables", {"cfg flags": (("flag",), ("enabled",))}),
        ("trigger", "Audit"),
        ("set_by_setting", "set_by"),
        ("reason_setting", "a.b'c"),
        ("window_h", 0),
    ):
        with pytest.raises(ValueError, match=r"must|needs|positive"):
            LedgerSpec(**{**ok, field: bad})


def test_the_spec_keeps_a_frozen_copy_of_its_tables() -> None:
    tables = {"cfg.flags": [["flag"], ["enabled"]]}
    spec = LedgerSpec(ledger="cfg.o", tables=tables, set_by_setting="a.b", reason_setting="a.c")  # type: ignore[arg-type]
    tables["cfg.flags; drop"] = [["k"], ["v"]]
    assert dict(spec.tables) == {"cfg.flags": (("flag",), ("enabled",))}
    with pytest.raises(TypeError):
        spec.tables["x.y"] = (("k",), ("v",))  # type: ignore[index]
    assert dataclasses.replace(spec, window_h=2).tables == spec.tables


# -- the ledger watch ------------------------------------------------------------------------------


def test_trigger_faults_fire_both_ways() -> None:
    assert trigger_faults(SPEC, armed()) == []
    assert trigger_faults(SPEC, armed()[1:]) == ["cfg.flags: no config_override_audit trigger"]
    disabled = [{**t, "enabled": "D"} if t["tbl"] == "cfg.flags" else t for t in armed()]
    assert trigger_faults(SPEC, disabled) == ["cfg.flags: config_override_audit trigger is DISABLED"]
    widened = [{**t, "args": t["args"] + "handler\\000"} if t["tbl"] == "cfg.actions" else t for t in armed()]
    assert trigger_faults(SPEC, widened) == [
        "cfg.actions: trigger args ['feature,action', 'enabled', 'lane', 'handler'] "
        "!= ['feature,action', 'enabled', 'lane']"
    ]
    renamed = dataclasses.replace(SPEC, trigger="knob_audit")
    assert trigger_faults(renamed, []) == ["cfg.flags: no knob_audit trigger", "cfg.actions: no knob_audit trigger"]


def test_the_ledger_watch_judges_every_way_and_its_sentences_are_pinned() -> None:
    ok = judge(SPEC, armed(), [], [])
    assert (ok.status, ok.detail) == (
        Status.OK,
        "2 audit triggers armed; every operational value matches its newest cfg.overrides row",
    )
    assert ok.metrics == {"triggers": 2, "diverged": 0, "unattributed": 0, "diverged_knobs": []}

    div = [{"domain": "cfg.flags", "knob": "work.enabled", "live": False, "ledger": True}]
    down = judge(SPEC, armed(), div, [])
    assert down.status is Status.DOWN
    assert down.detail == (
        "runtime-override ledger does not match what is in force: cfg.flags work.enabled: table False != ledger True"
    )
    msg = "cfg.flags work.enabled: table False != ledger True"
    assert down.subjects == {msg: msg}
    assert down.metrics["diverged_knobs"] == ["cfg.flags:work.enabled"]

    un = [{"domain": "cfg.flags", "knob": "work.enabled", "set_by": "sql:app"}] * 2
    warn = judge(SPEC, armed(), [], un)
    assert (warn.status, warn.detail) == (
        Status.WARN,
        "2 operational write(s) in 24h set no actor: cfg.flags:work.enabled by sql:app",
    )
    assert judge(dataclasses.replace(SPEC, window_h=6), armed(), [], un).detail.startswith(
        "2 operational write(s) in 6h"
    )
    assert judge(SPEC, armed()[:-1], [], un).status is Status.DOWN, "a missing trigger outranks the WARN"


def test_the_listing_keeps_what_is_in_force_and_carries_the_verdict() -> None:
    at = dt.datetime(2026, 11, 12, 15, tzinfo=dt.UTC)
    row = {
        "id": 1,
        "domain": "cfg.flags",
        "knob": "work.enabled",
        "value": True,
        "set_by": "b",
        "reason": "r",
        "set_at": at,
    }
    gone = {**row, "knob": "gone.enabled", "value": None}
    body = listing([row, gone], [row, {**row, "set_at": None}], judge(SPEC, armed(), [], []), hours=24)
    assert list(body) == ["active", "recent", "window_h", "knobs_by_domain", "audit"]
    assert [r["knob"] for r in body["active"]] == ["work.enabled"], "a deleted knob is not in force"
    assert body["active"][0]["set_at"] == at.isoformat() and body["recent"][1]["set_at"] is None
    assert body["knobs_by_domain"] == {"cfg.flags": 1} and body["window_h"] == 24
    assert body["audit"]["status"] == "ok"
    json.dumps(body)


# -- the live view and its drift watch -------------------------------------------------------------


def test_the_view_says_each_value_and_where_it_came_from(monkeypatch: pytest.MonkeyPatch) -> None:
    body = view(DOMAINS)
    assert (body["n_domains"], body["n_knobs"], body["plugins"]) == (1, 6, None)
    assert body["sources"] == {"default": 6} and body["tunables_from_env"] == []
    assert body["domains"][0]["domain"] == "t_risk" and len(body["domains"][0]["fingerprint"]) == 16
    assert CANARY not in json.dumps(body, default=str), "a secret is masked by class"

    monkeypatch.setenv("T_RISK_LOSS_LIMIT_R", "2.5")
    monkeypatch.setenv("T_RISK_MAX_CARDS", "5")  # OPERATIONAL from env: a source, never drift
    body = view(DOMAINS, plugins={"names": ["p"]})
    assert body["tunables_from_env"] == ["t_risk.loss_limit_r (T_RISK_LOSS_LIMIT_R)"]
    assert body["tunables_overridden"] == [{"knob": "t_risk.loss_limit_r", "env": "T_RISK_LOSS_LIMIT_R", "value": 2.5}]
    assert body["sources"] == {"default": 4, "env": 2} and body["plugins"] == {"names": ["p"]}

    monkeypatch.setenv("T_RISK_LOSS_LIMIT_R", "3.0")  # repeats the code default: listed apart, not drift
    body = view(DOMAINS)
    assert body["tunables_from_env"] == [] and body["tunables_env_default"] == [
        "t_risk.loss_limit_r (T_RISK_LOSS_LIMIT_R)"
    ]


@dataclasses.dataclass(frozen=True)
class _Decl:
    expected: Any = None

    def moved(self, value: Any) -> bool:
        return self.expected is not None and value != self.expected


_W: dict[str, Any] = {"declared_at": "decl.py", "view_at": "GET /config"}
_O = {"knob": "t_risk.loss_limit_r", "env": "T_LOSS", "value": 2.5}


def test_the_drift_watch_judges_every_way_and_its_sentences_are_pinned() -> None:
    ok = judge_drift([], {}, **_W)
    assert (ok.status, ok.detail) == (
        Status.OK,
        "0 TUNABLE override(s), all 0 declared; 0 env var(s) repeat the code default (not drift) (GET /config)",
    )
    declared = judge_drift([_O], {"T_LOSS": _Decl()}, repeated=2, **_W)
    assert declared.status is Status.OK and declared.detail.startswith("1 TUNABLE override(s), all 1 declared; 2 env")

    undeclared = judge_drift([_O], {}, repeated=9, **_W)
    assert undeclared.detail == (
        "the box and its declared overrides (decl.py) disagree: 1 UNDECLARED: T_LOSS; 0 of 1 override(s) declared; "
        "9 env var(s) repeat the code default (not drift)"
    )
    assert undeclared.subjects == {"T_LOSS": "UNDECLARED: t_risk.loss_limit_r (T_LOSS) = 2.5"}
    assert (undeclared.metrics["undeclared"], undeclared.metrics["env_repeats_default"]) == (1, 9)

    moved = judge_drift([_O], {"T_LOSS": _Decl(2.0)}, **_W)
    assert moved.subjects == {"T_LOSS": "MOVED: t_risk.loss_limit_r (T_LOSS) = 2.5, declared 2.0"}
    stale = judge_drift([], {"T_GONE": _Decl(1)}, **_W)
    assert stale.subjects == {
        "T_GONE": "STALE: T_GONE is declared but the box no longer overrides it (retire the declaration)"
    }
    assert stale.metrics["stale_declarations"] == ["T_GONE"]

    many = [{"knob": f"k.{i}", "env": f"T_{i:02d}", "value": i} for i in range(13)]
    assert judge_drift(many, {}, **_W).detail.count(", ") == 11 and " ..." in judge_drift(many, {}, **_W).detail


# -- the graded-row stamp and its watch ------------------------------------------------------------


def test_the_stamp_set_is_derived_and_moves_with_a_tunable_only(monkeypatch: pytest.MonkeyPatch) -> None:
    assert domains_for(DOMAINS, "t.decisions") == (Risk,) and domains_for(DOMAINS, "t.other") == ()
    with pytest.raises(ValueError, match="not a stamped table"):
        stamp(DOMAINS, "t.other", stamped=("t.decisions",), git_sha=None)
    base = stamp(DOMAINS, "t.decisions", stamped=("t.decisions",), git_sha="abc")
    assert base.git_sha == "abc" and set(base.values["t_risk"]) == {
        "loss_limit_r",
        "halted",
        "max_cards",
        "budget_capacity",
    }
    monkeypatch.setenv("T_RISK_HOST", "elsewhere")  # topology
    monkeypatch.setenv("T_RISK_API_SECRET", "rotated")  # secret
    assert stamp(DOMAINS, "t.decisions", stamped=("t.decisions",), git_sha=None).fp == base.fp
    monkeypatch.setenv("T_RISK_LOSS_LIMIT_R", "0.5")  # tunable
    moved = stamp(DOMAINS, "t.decisions", stamped=("t.decisions",), git_sha=None)
    assert moved.fp != base.fp and moved.values["t_risk"]["loss_limit_r"] == 0.5


_SINCE = dt.datetime(2026, 11, 12, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("audit", "status", "detail"),
    [
        ({"stamp_since": _SINCE, "rows": 40, "unstamped_after": 0, "unresolved": 0, "fingerprints": 1}, Status.OK,
         "1 graded table(s) stamped: t.decisions 40 rows/1 fp"),
        ({"stamp_since": None, "rows": 0}, Status.OK, "1 graded table(s) stamped: t.decisions 0 rows/0 fp"),
        ({"stamp_since": _SINCE, "rows": 40, "unstamped_after": 3}, Status.DOWN,
         "t.decisions: 3 row(s) written after the stamp shipped carry NULL config_fp"),
        ({"stamp_since": _SINCE, "rows": 40, "unresolved": 2}, Status.DOWN,
         "t.decisions: 2 row(s) carry a config_fp cfg.versions cannot resolve"),
        ({"stamp_since": None, "rows": 40, "unstamped_recent": 5}, Status.DOWN,
         "t.decisions: 5 unstamped row(s) in the last hour and no cfg.versions row -- the writer does not stamp"),
        # a deploy after the session: the day's pre-stamp rows are in the window, none in the last hour
        ({"stamp_since": None, "rows": 40, "unstamped_recent": 0}, Status.OK,
         "1 graded table(s) stamped: t.decisions 40 rows/0 fp"),
    ],
)  # fmt: skip
def test_the_unstamped_watch_judges_every_way_and_its_sentences_are_pinned(
    audit: dict[str, Any], status: Status, detail: str
) -> None:
    got = judge_unstamped({"t.decisions": audit}, versions_table="cfg.versions")
    assert (got.status, got.detail) == (status, detail)
    if status is Status.DOWN:
        assert got.subjects == {"t.decisions": detail}
    if audit.get("stamp_since"):
        assert got.metrics["t.decisions"]["stamp_since"] == _SINCE.isoformat()


def test_the_unstamped_watch_names_the_stamp_column_it_is_given() -> None:
    got = judge_unstamped({"t.d": {"unstamped_after": 1}}, versions_table="v.t", fp_column="cfg_hash")
    assert got.detail == "t.d: 1 row(s) written after the stamp shipped carry NULL cfg_hash"
