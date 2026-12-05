"""watch.surfaces: the join attaches every watcher layer, an unwatched row is counted, and a watcher
that names nothing in its pool is a finding."""

from __future__ import annotations

import pytest

from platform_kit.watch.surfaces import (
    Surface,
    attach,
    bad_refs,
    dedupe,
    in_pool,
    stale_keys,
    unwatched,
    unwatched_by_kind,
)


def _row(i: str, *w: str) -> Surface:
    kind = i.split(":", 1)[0]
    return Surface(i, kind, "f", "l", tuple(w), "src")


POOLS = {
    "alert": (frozenset({"JobDown"}), "the rule list"),
    "sweep": (frozenset({"jobs", "notify-*"}), "the sweep checks"),
}


def test_must_fire_a_row_nobody_watches_is_counted() -> None:
    rows = attach([_row("producer:a"), _row("daemon:b")], kind_wide={"daemon": ("alert:JobDown",)})
    assert [r.id for r in unwatched(rows)] == ["producer:a"]
    assert unwatched_by_kind(rows, ("producer", "daemon", "route")) == {"producer": 1, "daemon": 0, "route": 0}


def test_must_fire_a_watcher_that_names_nothing_is_a_finding() -> None:
    rows = [_row("producer:a", "alert:Gone", "sweep:notify-x", "sweep:notify-", "pager:x", "nocolon", "alert:-x")]
    got = bad_refs(rows, POOLS)
    assert got == [
        "producer:a: alert 'Gone' is not in the rule list -- renamed, deleted, or never existed",
        "producer:a: sweep 'notify-' is not in the sweep checks -- renamed, deleted, or never existed",
        "producer:a: watcher 'pager:x' is not alert:<name> | sweep:<name>",
        "producer:a: watcher 'nocolon' is not alert:<name> | sweep:<name>",
        "producer:a: watcher 'alert:-x' is not alert:<name> | sweep:<name>",
    ]


def test_attach_orders_layers_then_kind_wide_then_via_and_dedupes() -> None:
    rows = [_row("lane:x", "alert:Own"), _row("producer:p"), _row("route:r")]
    got = {
        r.id: r.watched_by
        for r in attach(
            rows,
            layers=({"producer:p": ("alert:Hand",)}, {"producer:p": ("watchdog:w", "alert:Hand")}),
            kind_wide={"route": ("sweep:jobs",)},
            via={"lane:x": ("producer:p", "producer:missing"), "route:r": ("route:r",)},
        )
    }
    assert got == {
        "lane:x": ("alert:Own", "alert:Hand", "watchdog:w"),
        "producer:p": ("alert:Hand", "watchdog:w"),
        "route:r": ("sweep:jobs",),
    }


def test_attach_with_nothing_keeps_rows() -> None:
    rows = [_row("producer:a", "alert:X")]
    assert attach(rows) == rows


def test_dedupe_keeps_the_first_row_per_id() -> None:
    a, b = _row("producer:a", "alert:1"), _row("producer:a", "alert:2")
    assert dedupe([a, _row("route:r"), b]) == [a, _row("route:r")]


def test_an_undeclared_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="undeclared kind"):
        unwatched_by_kind([_row("lane:x")], ("producer",))


def test_stale_keys_are_declared_watchers_for_gone_surfaces() -> None:
    assert stale_keys(["producer:gone", "producer:a", "daemon:z"], [_row("producer:a")]) == [
        "daemon:z",
        "producer:gone",
    ]


@pytest.mark.parametrize(
    ("name", "pool", "want"),
    [
        ("jobs", frozenset({"jobs"}), True),
        ("notify-x", frozenset({"notify-*"}), True),
        ("notifyx", frozenset({"notify-*"}), False),
        ("notify-", frozenset({"notify-*"}), False),
        ("anything", frozenset({"*"}), False),
        ("a", frozenset({"-*"}), False),
    ],
)
def test_in_pool_templates(name: str, pool: frozenset[str], want: bool) -> None:
    assert in_pool(name, pool) is want
