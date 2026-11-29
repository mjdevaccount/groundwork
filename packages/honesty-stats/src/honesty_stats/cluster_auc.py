"""ROC AUC with a CLUSTER-bootstrap interval.

WHY NOT HANLEY-McNEIL. Its standard error treats every row as an independent draw. Rows that share
a cluster (outcomes that ride one shared path) are not: a few hundred rows drawn from five clusters
carry about five clusters' worth of spread, and an interval from the row count is far too narrow.
The interval here resamples whole CLUSTERS and refuses to exist below `min_clusters` of them.

WHY NOT `scipy.stats.bootstrap`. It resamples observations, not groups of them, and a draw whose rows
are all one class has no AUC: scipy carries that NaN into the percentile. Here the cluster ids are
resampled with replacement, a one-class draw is dropped and counted, and the interval is withheld
when more than half the draws were unusable. The rank arithmetic is scipy's (`rankdata`, ties
averaged: the Mann-Whitney identity scikit-learn's `roc_auc_score` uses), so the point estimate
agrees with it to float precision.

STRATA. Scores from different models live on different scales, so a pair whose positive and
negative came from two models says nothing about either. With `strata` the AUC is the stratified
Mann-Whitney: pairs form WITHIN a stratum only and pool pair-weighted, the AUC of "every model on
its own rows".

Seeded: the same rows give the same interval on every run.

Invariants:
    - Importing this module loads numpy, not scipy (`rankdata` is imported when an AUC is computed).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Hashable, Sequence

    from numpy.typing import NDArray

#: Below this many clusters there is no interval: five clusters cannot estimate their own spread.
MIN_CLUSTERS = 10
#: The default bootstrap draw count.
N_BOOT = 1000


def _u(scores: NDArray[np.float64], labels: NDArray[np.int_]) -> tuple[float, int]:
    """Return the positives' Mann-Whitney U and the pair count (0 pairs for a one-class sample)."""
    from scipy.stats import rankdata

    n_pos = int(labels.sum())
    n_neg = int(labels.size - n_pos)
    if n_pos == 0 or n_neg == 0:
        return 0.0, 0
    ranks = rankdata(scores)
    return float(ranks[labels == 1].sum() - n_pos * (n_pos + 1) / 2), n_pos * n_neg


def auc(scores: NDArray[np.float64], labels: NDArray[np.int_], strata: NDArray[np.intp] | None = None) -> float | None:
    """Return the Mann-Whitney AUC (ties count half).

    Args:
        scores: The scores, higher meaning more likely positive.
        labels: The 0/1 labels, aligned to `scores`.
        strata: Integer stratum codes, aligned; pairs then form within a stratum only and pool
            pair-weighted.

    Returns:
        The AUC, or None when no stratum holds both classes.
    """
    if strata is None:
        u, pairs = _u(scores, labels)
    else:
        u, pairs = 0.0, 0
        for k in np.unique(strata):
            m = strata == k
            uk, pk = _u(scores[m], labels[m])
            u, pairs = u + uk, pairs + pk
    return None if pairs == 0 else float(u / pairs)


def cluster_bootstrap_auc(
    scores: Sequence[float],
    labels: Sequence[int],
    clusters: Sequence[Hashable],
    *,
    n_boot: int = N_BOOT,
    level: float = 0.95,
    seed: int = 0,
    min_clusters: int = MIN_CLUSTERS,
    strata: Sequence[Hashable] | None = None,
) -> dict[str, Any]:
    """Return the AUC and a percentile interval from resampling whole clusters.

    Args:
        scores: The scores.
        labels: The 0/1 labels.
        clusters: Each row's cluster id; a draw resamples cluster ids with replacement.
        n_boot: The number of bootstrap draws.
        level: The interval's coverage.
        seed: The generator seed.
        min_clusters: Fewer clusters than this withhold the interval.
        strata: Each row's stratum (see `auc`), or None.

    Returns:
        `auc` (rounded to 4 places, None when undefined), `lo`/`hi` (the interval), `p_le_half` (the
        one-sided share of draws at or below 0.5), `n`, `n_pos`, `n_clusters`, `n_boot` (usable
        draws), `level` and `method`. `lo`, `hi` and `p_le_half` are None, never a narrow guess,
        below `min_clusters`, for a one-class sample, or when most draws were one-class; `auc` is
        None too when a score is non-finite (a NaN has no rank).

    Raises:
        ValueError: The inputs differ in length.
    """
    if not (len(scores) == len(labels) == len(clusters)) or (strata is not None and len(strata) != len(scores)):
        raise ValueError("scores, labels and clusters must align")
    s = np.asarray(scores, dtype=float)
    y = np.asarray(labels, dtype=int)
    st = None if strata is None else np.unique([str(k) for k in strata], return_inverse=True)[1]
    groups: dict[Hashable, list[int]] = {}
    for i, c in enumerate(clusters):
        groups.setdefault(c, []).append(i)
    point = auc(s, y, st) if len(s) and bool(np.isfinite(s).all()) else None
    out: dict[str, Any] = {
        "auc": None if point is None else round(point, 4),
        "lo": None,
        "hi": None,
        "p_le_half": None,
        "n": len(s),
        "n_pos": int(y.sum()),
        "n_clusters": len(groups),
        "n_boot": 0,
        "level": level,
        "method": "cluster_bootstrap" if st is None else "stratified_cluster_bootstrap",
    }
    if point is None or len(groups) < min_clusters:
        return out
    members = [np.asarray(v) for v in groups.values()]
    rng = np.random.default_rng(seed)
    draws: list[float] = []
    for _ in range(n_boot):
        sel = np.concatenate([members[j] for j in rng.integers(0, len(members), len(members))])
        a = auc(s[sel], y[sel], None if st is None else st[sel])
        if a is not None:
            draws.append(a)
    if len(draws) < n_boot // 2:
        return out
    tail = (1.0 - level) / 2.0
    lo, hi = np.quantile(np.asarray(draws), [tail, 1.0 - tail])
    out.update(
        lo=round(float(lo), 4),
        hi=round(float(hi), 4),
        n_boot=len(draws),
        p_le_half=round(float(np.mean(np.asarray(draws) <= 0.5)), 4),
    )
    return out


__all__ = ["MIN_CLUSTERS", "N_BOOT", "auc", "cluster_bootstrap_auc"]
