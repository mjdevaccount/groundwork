"""purged_cv: path counts pinned to the published values; purge and embargo invariants."""

from __future__ import annotations

from honesty_stats import purged_cv as pcv


def test_path_counts() -> None:
    assert pcv.num_paths(6, 2) == 5  # C(N - 1, k - 1)
    assert pcv.num_paths(8, 2) == 7
    assert pcv.num_paths(10, 2) == 9
    assert pcv.num_paths(12, 2) == 11
    assert pcv.num_paths(6, 3) == 10
    assert pcv.num_paths(6, 1) == 1  # plain purged K-fold


def test_split_counts_are_not_path_counts() -> None:
    assert pcv.num_splits(6, 2) == 15
    assert pcv.num_splits(6, 2) != pcv.num_paths(6, 2)
    assert pcv.num_splits(10, 3) == 120


def test_invalid_k_counts_nothing() -> None:
    assert pcv.num_paths(5, 0) == 0
    assert pcv.num_paths(5, 6) == 0
    assert pcv.num_splits(5, 6) == 0
    assert pcv.cpcv_splits(5, 0) == []


def test_merge_spans() -> None:
    assert pcv.merge_spans([]) == []
    assert pcv.merge_spans([(10, 12), (0, 3), (4, 5), (11, 20), (30, 31)]) == [(0, 5), (10, 20), (30, 31)]


def test_purge_drops_only_overlapping_spans() -> None:
    train = [(0, (0, 9)), (1, (95, 104)), (2, (110, 119)), (3, (108, 115))]
    assert pcv.purge_train(train, [(100, 109)]) == [0, 2]


def test_embargo_is_forward_time_based_and_skips_gaps() -> None:
    train = [
        (0, (90, 99)),  # before the test block: untouched (one-sided)
        (1, (110, 119)),  # t0 = 110 in (109, 139]: embargoed
        (2, (139, 148)),  # t0 = 139: embargoed (the upper end is inclusive)
        (3, (140, 149)),  # t0 = 140 > 139: survives
        (4, (5000, 5009)),  # after a long gap: survives
    ]
    assert pcv.embargo_train(train, [(100, 109)], embargo=30) == [0, 3, 4]


def test_embargo_zero_disables() -> None:
    assert pcv.embargo_train([(0, (110, 119))], [(100, 109)], embargo=0) == [0]


def test_make_folds_shapes_and_no_leakage() -> None:
    group_of = [0, 0, 1, 1, 2, 2, 3, 3]
    spans = [(i * 100, i * 100 + 9) for i in range(8)]
    folds = pcv.make_folds(group_of, spans, n_groups=4, k=2, embargo=30)
    assert len(folds) == pcv.num_splits(4, 2) == 6
    for train_idx, test_idx in folds:
        assert not set(train_idx) & set(test_idx)
        test_spans = [spans[i] for i in test_idx]
        for ti in train_idx:
            assert not any(pcv.spans_overlap(spans[ti], s) for s in test_spans)


def test_make_folds_purges_overlap_at_a_boundary_and_skips_an_empty_test_group() -> None:
    group_of = [0, 0, 1, 1]
    spans = [(0, 9), (20, 35), (30, 45), (60, 69)]
    folds = pcv.make_folds(group_of, spans, n_groups=2, k=1, embargo=0)
    g1 = next(tr for tr, te in folds if set(te) == {2, 3})
    assert 1 not in g1  # (20, 35) overlaps (30, 45)
    assert 0 in g1
    assert len(pcv.make_folds(group_of, spans, n_groups=3, k=1, embargo=0)) == 2  # group 2 is empty
