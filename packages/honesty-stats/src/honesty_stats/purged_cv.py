"""Purged and embargoed combinatorial cross-validation (CPCV; Lopez de Prado, 2018, ch. 7 and 12).

Honest out-of-sample folds for data whose labels OVERLAP in time. Two leakage channels, two
defenses:

- PURGE: a training observation whose label span `[t0, t1]` intersects any test observation's
  span has seen the test outcome; it is dropped.
- EMBARGO: serial correlation leaks just past a test block's trailing edge; training observations
  that START within an embargo window after the block ends are dropped.

CPCV partitions the timeline into N contiguous groups and holds out k of them. That gives
`C(N, k)` train/test SPLITS but only `C(N - 1, k - 1)` distinct out-of-sample PATHS (full
reconstructions of the timeline). The two are different integers, and counting splits as paths
overstates the evidence. `k >= 2` gives combinatorial paths; `k = 1` is plain purged K-fold
(one path).

Spans are inclusive integer ordinals in ONE time unit (minutes, say). Two deliberate departures
from the reference implementations, both safe:

- The embargo is a TIME delta in that unit, not a row count. On irregularly sampled data with gaps
  a fixed row count spans very different wall-clock gaps; a delta does not bleed across a gap
  longer than itself.
- The purge tests each test observation's span (merged into contiguous intervals), a superset of
  the reference's one bounding interval per block: it can only purge more, never less.

scikit-learn ships no purged splitter; skfolio's `CombinatorialPurgedCV` purges by row count and
needs scikit-learn. This module is the standard library alone.
"""

from __future__ import annotations

from itertools import combinations
from math import comb
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

#: `(t0, t1)`: an observation's label span, inclusive integer ordinals.
Span = tuple[int, int]


def num_paths(n_groups: int, k: int) -> int:
    """Return the number of distinct out-of-sample paths, `C(N - 1, k - 1)`.

    Equal to `(k / N) * C(N, k)`; the binomial form is an exact integer. It is NOT the split count.

    Returns:
        The count, or 0 for `k` outside `[1, n_groups]`.
    """
    if k < 1 or k > n_groups:
        return 0
    return comb(n_groups - 1, k - 1)


def num_splits(n_groups: int, k: int) -> int:
    """Return the number of train/test splits, `C(N, k)`: one per choice of k test groups.

    Returns:
        The count, or 0 for `k` outside `[1, n_groups]`.
    """
    if k < 1 or k > n_groups:
        return 0
    return comb(n_groups, k)


def spans_overlap(a: Span, b: Span) -> bool:
    """Return whether two inclusive spans intersect: `a.t0 <= b.t1 and b.t0 <= a.t1`."""
    return a[0] <= b[1] and b[0] <= a[1]


def merge_spans(spans: Sequence[Span]) -> list[Span]:
    """Return the minimal sorted list of contiguous intervals covering `spans` (adjacent ones join)."""
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[list[int]] = [list(ordered[0])]
    for a, b in ordered[1:]:
        if a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def purge_train(train: Sequence[tuple[int, Span]], test_spans: Sequence[Span]) -> list[int]:
    """Return the training indices that survive purging, in input order.

    A training observation is dropped when its span intersects any test span. The test spans are
    merged into contiguous intervals first, so the cost is O(train x intervals), not
    O(train x test); within a contiguous group the result is the same as testing every span.

    Args:
        train: `(index, span)` per training observation.
        test_spans: The test observations' spans.
    """
    intervals = merge_spans(test_spans)
    return [idx for idx, sp in train if not any(spans_overlap(sp, iv) for iv in intervals)]


def embargo_train(train: Sequence[tuple[int, Span]], test_spans: Sequence[Span], embargo: int) -> list[int]:
    """Return the training indices that survive a one-sided FORWARD embargo, in input order.

    A training observation is dropped when its start `t0` falls in `(end, end + embargo]` for the
    end of any merged test interval. Training observations before a test block are never touched.

    Args:
        train: `(index, span)` per training observation.
        test_spans: The test observations' spans.
        embargo: The window, in the spans' time unit; `<= 0` disables the embargo.
    """
    if embargo <= 0:
        return [idx for idx, _ in train]
    ends = [iv[1] for iv in merge_spans(test_spans)]
    return [idx for idx, sp in train if not any(end < sp[0] <= end + embargo for end in ends)]


def cpcv_splits(n_groups: int, k: int) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Return all `C(N, k)` `(train_groups, test_groups)` partitions of the group ids `0..N-1`.

    Returns:
        One pair per k-subset of test groups (train is the complement), or `[]` for `k` outside
        `[1, n_groups]`.
    """
    if k < 1 or k > n_groups:
        return []
    groups = range(n_groups)
    out = []
    for test in combinations(groups, k):
        held = set(test)
        out.append((tuple(g for g in groups if g not in held), test))
    return out


def make_folds(
    group_of: Sequence[int], spans: Sequence[Span], n_groups: int, k: int, embargo: int
) -> list[tuple[list[int], list[int]]]:
    """Materialise purged and embargoed CPCV folds over the observation indices `0..len(spans)-1`.

    For each split, the test indices are the observations in the test groups; the training
    indices are those in the training groups, PURGED against the test spans (label overlap on
    either side) and then EMBARGOED after each test block. A split whose test groups hold no
    observation is skipped.

    Args:
        group_of: The contiguous, time-ordered group id (`0..N-1`) of each observation.
        spans: Each observation's label span.
        n_groups: N.
        k: The number of test groups per split.
        embargo: The forward embargo, in the spans' time unit.

    Returns:
        `(train_idx, test_idx)` per split, each ascending.
    """
    folds: list[tuple[list[int], list[int]]] = []
    for train_g, test_g in cpcv_splits(n_groups, k):
        held, kept_g = set(test_g), set(train_g)
        test_idx = [i for i, g in enumerate(group_of) if g in held]
        if not test_idx:
            continue
        test_spans = [spans[i] for i in test_idx]
        train_pairs = [(i, spans[i]) for i, g in enumerate(group_of) if g in kept_g]
        kept = set(purge_train(train_pairs, test_spans)) & set(embargo_train(train_pairs, test_spans, embargo))
        folds.append(([i for i, _ in train_pairs if i in kept], test_idx))
    return folds


__all__ = [
    "Span",
    "cpcv_splits",
    "embargo_train",
    "make_folds",
    "merge_spans",
    "num_paths",
    "num_splits",
    "purge_train",
    "spans_overlap",
]
