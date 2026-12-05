"""queue_status: depth and head-of-line age against thresholds; a recent dead letter is a warn."""

from __future__ import annotations

import pytest

from platform_kit.queue.pgmq import QueueThresholds, queue_status


def test_must_fire_an_unreadable_depth_is_down() -> None:
    assert queue_status(None, None, 0) == "down"


@pytest.mark.parametrize(
    ("depth", "age", "dead", "want"),
    [
        (0, None, 0, "ok"),
        (49, 1799, 0, "ok"),
        (50, None, 0, "warn"),
        (0, 1800, 0, "warn"),
        (0, None, 1, "warn"),
        (500, None, 0, "down"),
        (0, 7200, 0, "down"),
        (499, 7199, 3, "warn"),
        (0, None, None, "ok"),
    ],
)
def test_the_default_ladder(depth: int, age: int | None, dead: int | None, want: str) -> None:
    assert queue_status(depth, age, dead) == want


def test_thresholds_are_the_callers() -> None:
    t = QueueThresholds(depth_warn=2, depth_down=3, age_warn_s=10, age_down_s=20)
    assert queue_status(2, None, 0, t) == "warn"
    assert queue_status(3, None, 0, t) == "down"
    assert queue_status(0, 20, 0, t) == "down"


@pytest.mark.parametrize(
    "kw",
    [{"depth_warn": 0}, {"depth_warn": 600}, {"age_warn_s": 0}, {"age_warn_s": 9000}],
)
def test_a_ladder_that_cannot_order_is_refused(kw: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="QueueThresholds"):
        QueueThresholds(**kw)
