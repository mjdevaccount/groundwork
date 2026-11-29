"""sample_weighting: average uniqueness, hand-checked against the reciprocal-then-mean definition."""

from __future__ import annotations

import pytest

from honesty_stats import sample_weighting as sw


def test_a_single_label_is_fully_unique() -> None:
    u = sw.avg_uniqueness([(0, 9)])
    assert u == pytest.approx([1.0])
    assert sw.effective_n(u) == pytest.approx(1.0)


def test_full_overlap_halves_uniqueness() -> None:
    u = sw.avg_uniqueness([(0, 9), (0, 9)])
    assert u == pytest.approx([0.5, 0.5])
    assert sw.effective_n(u) == pytest.approx(1.0)


def test_partial_overlap_hand_checked() -> None:
    # 0-4 c=1, 5-9 c=2, 10-14 c=1: (5 * 1 + 5 * 0.5) / 10 = 0.75 each
    u = sw.avg_uniqueness([(0, 9), (5, 14)])
    assert u == pytest.approx([0.75, 0.75])
    assert sw.effective_n(u) == pytest.approx(1.5)


def test_reciprocal_then_mean_not_inverse_of_mean() -> None:
    # 0-1 c=1, 2-3 c=3: (2 * 1 + 2 / 3) / 4, not 1 / mean(c) = 0.5
    u = sw.avg_uniqueness([(0, 3), (2, 3), (2, 3)])
    assert u[0] == pytest.approx((2 * 1.0 + 2 * (1.0 / 3.0)) / 4.0)
    assert u[0] != pytest.approx(0.5)


def test_disjoint_labels_skip_the_gap_segment_between_them() -> None:
    assert sw.avg_uniqueness([(0, 4), (10, 14)]) == pytest.approx([1.0, 1.0])


def test_an_empty_span_weighs_zero_and_cannot_divide_by_zero() -> None:
    # (5, 3) is empty: it leaves concurrency 0 on [4, 5) beside (0, 10), which must be skipped
    u = sw.avg_uniqueness([(5, 3), (0, 10)])
    assert u[0] == 0.0
    assert u[1] == pytest.approx(10 / 11)


def test_uniqueness_is_in_the_unit_interval() -> None:
    for ui in sw.avg_uniqueness([(0, 30), (10, 40), (15, 20), (35, 60)]):
        assert 0.0 < ui <= 1.0 + 1e-12


def test_spans_from_timestamps_share_one_horizon() -> None:
    assert sw.spans_from_timestamps([0, 10], horizon=5) == [(0, 5), (10, 15)]
    assert sw.spans_from_timestamps([3], horizon=-2) == [(3, 3)]


def test_effective_n_from_timestamps_deflates_overlap() -> None:
    assert sw.effective_n_from_timestamps([], horizon=30) == 0.0
    assert sw.effective_n_from_timestamps([0, 100], horizon=30) == pytest.approx(2.0)
    dense = sw.effective_n_from_timestamps(list(range(0, 100, 5)), horizon=30)
    assert 1.0 < dense < 20.0


def test_uniqueness_by_group_spreads_each_group_to_one() -> None:
    assert sw.uniqueness_by_group(["a", "a", "b", None]) == pytest.approx([0.5, 0.5, 1.0, 1.0])
    assert sw.uniqueness_by_group([]) == []


def test_weighted_rate_and_brier() -> None:
    w = [0.75, 0.75]
    assert sw.weighted_rate(w, [1, 0]) == pytest.approx(0.5)
    # (0.75 * 0.16 + 0.75 * 0.36) / 1.5
    assert sw.weighted_brier(w, [0.6, 0.6], [1, 0]) == pytest.approx(0.26)


def test_zero_weight_guards() -> None:
    assert sw.weighted_rate([], []) is None
    assert sw.weighted_brier([], [], []) is None
    assert sw.avg_uniqueness([]) == []
    with pytest.raises(ValueError, match="shorter"):
        sw.weighted_rate([1.0, 1.0], [1])
