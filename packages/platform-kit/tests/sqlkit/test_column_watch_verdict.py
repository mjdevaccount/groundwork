"""The column watch's judging half: the rule, the expiry classifier and the ladder's ORDER, pure."""

from __future__ import annotations

import pytest

from platform_kit.sqlkit.column_watch import (
    DEFAULT_ALSO,
    ROWS,
    Findings,
    Window,
    Wording,
    classify_suppressions,
    never_nonnull,
    verdict,
)
from platform_kit.watch.spec import Status

W = Window(days=30, min_rows=100)
TWO = {"s.a": "ts", "s.b": "ts"}
SCOPE0 = {"stale_backlog": [], "undecided": [], "n_backlog": 0}


def _names(prefix: str, n: int) -> list[str]:
    return [f"s.{prefix}{i:02d}" for i in range(n)]


# -- the rule ----------------------------------------------------------------------------------------
def test_never_nonnull_names_empty_columns_but_never_the_window_column() -> None:
    assert never_nonnull({ROWS: 100, "ts": 0, "a": 0, "b": 3}, "ts", 100) == ["a"]


def test_never_nonnull_refuses_to_judge_a_thin_window() -> None:
    assert never_nonnull({ROWS: 99, "a": 0}, "ts", 100) == []
    assert never_nonnull({"a": 0}, "ts", 100) == []


def test_a_window_needs_a_positive_span_and_floor() -> None:
    with pytest.raises(ValueError, match="positive"):
        Window(days=0, min_rows=100)
    with pytest.raises(ValueError, match="positive"):
        Window(days=30, min_rows=0)


# -- the expiry classifier ---------------------------------------------------------------------------
def test_classify_splits_column_keys_three_ways_and_holds_a_still_dead_one() -> None:
    judged = {"s.t": {"a", "b"}}
    out = classify_suppressions(["s.t.a", "s.t.b", "s.t.gone", "s.unwatched.x"], judged, ["s.t.a"], [], [])
    assert out == {"stale": ["s.t.b"], "phantom": ["s.t.gone"], "unjudged": ["s.unwatched.x"]}


def test_a_producer_key_is_judged_only_on_producer_evidence() -> None:
    judged = {"s.t": {"a"}}
    cleared, held, thin, retired = "s.t.a@src=live", "s.t.a@src=held", "s.t.a@src=eod", "s.t.a@src=old"
    other_table = "s.other.a@src=live"
    out = classify_suppressions(
        [cleared, held, thin, retired, other_table], judged, [held], [cleared, held], [cleared, held, thin]
    )
    # a producer on an UNJUDGED table is no evidence; one undeclared on a judged table is a phantom
    assert out == {"stale": [cleared], "phantom": [retired], "unjudged": sorted([thin, other_table])}


# -- the ladder ---------------------------------------------------------------------------------------
def _found(**kw: object) -> Findings:
    base: dict[str, object] = {"watched": TWO, "scope": SCOPE0}
    base.update(kw)
    return Findings(**base)  # type: ignore[arg-type]


def _detail(found: Findings, metrics: dict[str, object] | None = None) -> tuple[Status, str]:
    p = verdict(metrics or {}, found, window=W)
    return p.status, p.detail


def test_dead_columns_lead_and_every_other_finding_rides_along() -> None:
    status, detail = _detail(
        _found(
            dead=_names("d", 10),
            absent=["s.z", "s.y"],
            reopened=["s.r.*@p=v"],
            contradicted=["s.k.c@p=x"],
            unseen=[],
            stale_allow=["s.q.c"],
        )
    )
    assert status is Status.DOWN
    assert detail.startswith("10 column(s) with rows but NO values in 30d: s.d00, ")
    assert "s.d07 +2 more." in detail and "s.d08" not in detail
    assert " ALSO 2 watched table(s) do not exist: s.y, s.z." in detail
    assert " ALSO 1 CLOSED era(s) carry rows after their end: s.r.*@p=v." in detail
    assert "ZERO rows" not in detail, "an empty finding kind adds no clause"


def test_the_down_rungs_fire_in_order() -> None:
    order = [
        (
            "reopened",
            ["s.b.*@p=v", "s.a.*@p=w"],
            "2 CLOSED producer era(s) carry rows AFTER their declared end: s.a.*@p=w, s.b.*@p=v.",
        ),
        ("contradicted", _names("c", 9)[::-1], "9 not-written declaration(s) no longer hold: s.c00, s.c01"),
        ("absent", ["s.gone"], "1 watched table(s) DO NOT EXIST: s.gone."),
        ("stale_allow", ["s.b.c", "s.a.c"], "2 allow-list entr(y/ies) no longer suppress anything: s.b.c, s.a.c."),
    ]
    kw: dict[str, object] = {field: names for field, names, _ in order}
    for field, _, head in order:
        status, detail = _detail(_found(**kw))
        assert status is Status.DOWN
        assert detail.startswith(head), (field, detail)
        kw.pop(field)
    assert "+1 more" in _detail(_found(contradicted=_names("c", 9)))[1]


def test_the_scope_rungs_then_the_undeclared_one() -> None:
    stale = {"stale_backlog": _names("bk", 9), "undecided": ["s.u"], "n_backlog": 3}
    assert _detail(_found(scope=stale))[1].startswith("9 scope-backlog entr(y/ies) no longer apply: s.bk00")
    assert "+1 more." in _detail(_found(scope=stale))[1]
    undecided = {"stale_backlog": [], "undecided": ["s.u2", "s.u1"], "n_backlog": 3}
    assert _detail(_found(scope=undecided, undeclared=["s.x[p]"]))[1].startswith(
        "2 table(s) carry rows and have NO scope decision: s.u2, s.u1."
    )
    status, detail = _detail(_found(undeclared=["s.z[p]", "s.a[p]"], unseen=["s.q"]))
    assert status is Status.DOWN and detail.startswith(
        "2 table(s) carry a producer value nobody declared: s.a[p], s.z[p]."
    )


def test_the_did_not_look_tier_is_insufficient_never_ok() -> None:
    status, detail = _detail(_found(unseen=["s.y.*@p=b", "s.y.*@p=a"], unreadable=["s.u"]))
    assert status is Status.INSUFFICIENT and detail.startswith("2 declared producer(s) have ZERO rows in the last 30d")
    assert "s.y.*@p=a, s.y.*@p=b." in detail
    status, detail = _detail(_found(unreadable=_names("u", 9)))
    assert status is Status.INSUFFICIENT and "+1 more." in detail
    assert _detail(_found(thin=["s.a", "s.b"])) == (Status.INSUFFICIENT, "fewer than 100 rows in 30d on every table")


def test_an_unreadable_table_beside_a_thin_one_is_said_on_the_ok_line() -> None:
    watched = {f"s.t{i}": "ts" for i in range(5)}
    status, detail = _detail(_found(watched=watched, unreadable=["s.u"], thin=["s.t1"]))
    assert status is Status.OK
    assert detail == "every value column carries values in 30d across 3 table(s); thin: s.t1; unreadable: s.u"


def test_the_ok_line_says_what_was_decided_and_what_it_did_not_look_at() -> None:
    metrics: dict[str, object] = {"partitioned": {"s.a": {}}, "excluded": ["e1", "e2"], "closed_partitions": {"k": {}}}
    found = _found(
        thin_parts=["p1"],
        allowed=["s.a.c", "s.a.d"],
        scope={"stale_backlog": [], "undecided": [], "n_backlog": 7},
    )
    assert _detail(found, metrics) == (
        Status.OK,
        "every value column carries values in 30d across 2 table(s), 1 of them per producer; thin producer(s): 1; "
        "2 suppressed by the allow list; 2 not written by construction; 1 closed era(s) held shut; "
        "7 table(s) not yet in scope",
    )
    unknown = _found(scope={"stale_backlog": [], "undecided": [], "n_backlog": None})
    assert _detail(unknown)[1].endswith("; SCOPE COVERAGE UNKNOWN (catalog unreadable)")
    assert _detail(_found())[1] == "every value column carries values in 30d across 2 table(s)"
    assert _detail(_found(scope=None))[1] == "every value column carries values in 30d across 2 table(s)"


def test_a_scope_reader_that_is_absent_fires_no_scope_rung() -> None:
    assert _detail(_found(scope=None, undeclared=["s.a[p]"]))[1].startswith("1 table(s) carry a producer value")


def test_the_wording_is_the_callers_and_the_ladder_is_not() -> None:
    words = Wording(dead="{n} dead in {days}d (floor {min_rows}): {shown}.", also={"absent": "gone"})
    p = verdict({}, _found(dead=["s.a.c"], absent=["s.x"]), window=W, wording=words)
    assert p.detail == "1 dead in 30d (floor 100): s.a.c. ALSO 1 gone: s.x."
    p = verdict({}, _found(allowed=["s.a.c"]), window=W, wording=Wording(ok_allowed="; {n} excused"))
    assert p.detail.endswith("; 1 excused")


def test_a_partial_also_keeps_the_default_label_for_every_kind_it_leaves_out() -> None:
    words = Wording(also={"absent": "gone"})
    p = verdict({}, _found(dead=["s.a.c"], absent=["s.x"], unreadable=["s.u"]), window=W, wording=words)
    assert p.detail.endswith(f" ALSO 1 gone: s.x. ALSO 1 {DEFAULT_ALSO['unreadable']}: s.u.")


def test_configuration_objects_hash_by_identity() -> None:
    words, found = Wording(), _found()
    assert hash(words) == hash(words) and words != Wording()
    assert hash(found) == hash(found)


def test_the_metrics_ride_on_the_probe_unchanged() -> None:
    metrics: dict[str, object] = {"anything": [1]}
    assert verdict(metrics, _found(), window=W).metrics is metrics
