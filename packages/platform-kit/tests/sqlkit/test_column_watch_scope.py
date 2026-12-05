"""The scope verdict: every table carrying rows is watched, excused, backlogged or UNDECIDED, and a
backlog entry that outlived its condition is a finding of its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from platform_kit.sqlkit.column_watch import ScopeRules, classify_scope, unreadable

if TYPE_CHECKING:
    from collections.abc import Mapping

RULES = ScopeRules(
    exact={"app.audit_log": "append-only audit, no nullable facts"},
    prefix={"staging.": "loader scratch"},
    fragment={"_bak_": "a backup copy"},
    backlog=frozenset({"app.todo", "app.now_watched", "app.gone", "staging.moved"}),
)


def test_must_fire_an_undecided_table_is_named() -> None:
    got = classify_scope({"app.orders", "app.new_thing"}, {"app.orders"}, ScopeRules())
    assert got["undecided"] == ["app.new_thing"]


def test_the_four_buckets_and_the_stale_backlog() -> None:
    rows = {
        "app.orders",  # watched
        "app.audit_log",  # excused, exact
        "staging.raw",  # excused, prefix
        "app.orders_bak_1",  # excused, fragment
        "app.todo",  # backlogged
        "app.now_watched",  # backlogged AND watched -> stale
        "staging.moved",  # backlogged AND excused -> stale
        "app.fresh",  # undecided
    }
    got = classify_scope(rows, {"app.orders", "app.now_watched"}, RULES)
    assert got == {
        "undecided": ["app.fresh"],
        "stale_backlog": ["app.gone", "app.now_watched", "staging.moved"],
        "n_excused": 4,
        "n_backlog": 1,
    }


def test_precedence_is_exact_then_prefix_then_fragment() -> None:
    r = ScopeRules(exact={"a.b_bak_": "exact"}, prefix={"a.": "prefix"}, fragment={"_bak_": "frag"})
    assert r.out_of_scope("a.b_bak_") == "exact"
    assert r.out_of_scope("a.c_bak_") == "prefix"
    assert r.out_of_scope("z.c_bak_") == "frag"
    assert r.out_of_scope("z.c") is None


@pytest.mark.parametrize("field", ["exact", "prefix", "fragment"])
@pytest.mark.parametrize(("key", "why"), [("", "reason"), ("x.y", "   ")], ids=["blank_key", "blank_reason"])
def test_a_rule_without_a_key_or_a_reason_is_refused(field: str, key: str, why: str) -> None:
    with pytest.raises(ValueError, match=f"ScopeRules.{field}"):
        ScopeRules(**{field: {key: why}})  # type: ignore[arg-type]


def test_rules_are_frozen_copies() -> None:
    src = {"a.b": "why"}
    r = ScopeRules(exact=src, backlog={"a.c"})  # type: ignore[arg-type]
    src["a.z"] = "later"
    assert r.out_of_scope("a.z") is None
    assert isinstance(r.backlog, frozenset)
    with pytest.raises(TypeError):
        r.exact["a.q"] = "mutate"  # type: ignore[index]


def test_unreadable_claims_nothing_and_counts_none() -> None:
    got = unreadable()
    assert got["undecided"] == [] and got["stale_backlog"] == []
    assert got["n_excused"] is None and got["n_backlog"] is None
    assert "UNKNOWN" in got["note"]
    assert unreadable("x")["note"] == "x"


class _BrokenSession:
    """A session whose catalog read raises inside the savepoint (no database needed)."""

    def begin_nested(self) -> _BrokenSession:
        return self

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def execute(self, *_a: object, **_k: object) -> object:
        raise RuntimeError("catalog read refused")


def test_scope_probe_an_exception_is_unreadable_never_zeros() -> None:
    import asyncio

    from platform_kit.sqlkit.column_watch.reads import scope_probe

    async def main() -> Mapping[str, object]:
        return await scope_probe(RULES, min_rows=1)(_BrokenSession(), set())

    got = asyncio.run(main())
    assert got["n_excused"] is None and got["n_backlog"] is None and got["undecided"] == []
