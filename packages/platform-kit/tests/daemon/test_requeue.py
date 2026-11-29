"""requeue_failed: a failed batch goes back ahead of newer rows, bounded, oldest dropped first."""

from __future__ import annotations

import pytest

from platform_kit.daemon.requeue import requeue_failed


def test_keys_are_re_marked_and_items_prepended_in_order() -> None:
    pending = {"new"}  # marked while the flush was failing
    buffer: list[tuple[str, object]] = [("b", "later")]
    dropped = requeue_failed(pending, buffer, {"k1", "k2"}, [("a", 1), ("a", 2), ("b", 3)], max_items=100)
    assert dropped == 0
    assert pending == {"new", "k1", "k2"}
    assert buffer == [("a", 1), ("a", 2), ("b", 3), ("b", "later")]


def test_the_cap_drops_the_oldest_first_and_reports_the_count() -> None:
    buffer: list[object] = ["newest"]
    assert requeue_failed(set(), buffer, (), [1, 2, 3], max_items=2) == 2
    assert buffer == [3, "newest"]


def test_exactly_at_the_cap_drops_nothing() -> None:
    buffer: list[int] = [9]
    assert requeue_failed(set(), buffer, [], [1, 2], max_items=3) == 0
    assert buffer == [1, 2, 9]


def test_a_zero_cap_keeps_nothing_and_a_negative_one_is_refused() -> None:
    buffer = [1]
    assert requeue_failed(set(), buffer, [], [2], max_items=0) == 2
    assert buffer == []
    with pytest.raises(ValueError, match="max_items"):
        requeue_failed(set(), [], [], [], max_items=-1)


def test_keys_accept_any_iterable_once() -> None:
    pending: set[str] = set()
    requeue_failed(pending, [], (k for k in ["x", "y"]), [], max_items=1)
    assert pending == {"x", "y"}
