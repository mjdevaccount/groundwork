"""LabelCounter's `other` bucket, `totals` and `snapshot`: a counter over values the caller does not
choose (a library's failure reasons), every pair written each tick so a quiet one reads 0."""

from __future__ import annotations

import pytest

from platform_kit.daemon.gauges import Increments, LabelCounter, Total


def test_other_buckets_an_unchosen_value_instead_of_raising() -> None:
    c = LabelCounter("svc_x_total", "reason", ("a", "other"), other="other")
    assert c.count("r", "surprise").labels == {"role": "r", "reason": "other"}
    assert c.count("r", "a").labels == {"role": "r", "reason": "a"}
    assert c.snapshot() == {("r", "other"): 1, ("r", "a"): 1}


def test_other_must_be_a_member_of_the_closed_set() -> None:
    with pytest.raises(ValueError, match="must be one of"):
        LabelCounter("svc_x_total", "reason", ("a",), other="other")


def test_without_other_an_unknown_value_still_raises() -> None:
    with pytest.raises(ValueError, match="not one of"):
        LabelCounter("svc_x_total", "reason", ("a",)).count("r", "z")


def test_must_fire_totals_cover_every_pair_zeros_included() -> None:
    """A quiet (role, value) reads 0, never absent: absence is reserved for the writer stopping."""
    c = LabelCounter("svc_x_total", "reason", ("a", "b"))
    c.count("unit", "a")
    got = {(dict(t.labels or {})["role"], dict(t.labels or {})["reason"]): t.value for t in c.totals(("unit", "none"))}
    assert got == {("unit", "a"): 1.0, ("unit", "b"): 0.0, ("none", "a"): 0.0, ("none", "b"): 0.0}
    assert all(isinstance(t, Total) for t in c.totals(("unit",)))


def test_totals_land_through_increments_once() -> None:
    c = LabelCounter("svc_x_total", "reason", ("a", "b"))
    c.count("unit", "a")
    inc = Increments()
    first, _ = inc.reserve("svc", c.totals(("unit",)))
    c.count("unit", "a")
    second, _ = inc.reserve("svc", c.totals(("unit",)))
    third, _ = inc.reserve("svc", c.totals(("unit",)))
    assert [g.value for g in first] == [1.0, 0.0]
    assert [g.value for g in second] == [1.0, 0.0]
    assert [g.value for g in third] == [0.0, 0.0]


def test_clear_empties_the_snapshot() -> None:
    c = LabelCounter("svc_x_total", "reason", ("a",))
    c.count("r", "a")
    c.clear()
    assert c.snapshot() == {}
    assert [t.value for t in c.totals(("r",))] == [0.0]
