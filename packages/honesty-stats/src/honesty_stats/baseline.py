"""A hit rate read against the rate luck earns on the same items, with a cluster-bootstrap interval.

A hit rate read against a fixed number (50%, a coin) grades a labeller against the wrong yardstick
whenever the outcomes drift: when 53% of the items fell one way, a labeller that always names that
side hits 53% and knows nothing. Each function here builds the comparator from the labeller's OWN
items and reports the excess, `hit - base`, in hit-rate units (0.03 = three points above luck). The
excess is zero in expectation for an uninformed labeller, whatever its lean and whatever the drift,
which is what makes it comparable across labellers and windows.

- `independence_excess`: the labeller names one of a set of sides and the outcome takes one. Keep
  the labeller's own side mix (`q_c`) and the outcome mix on the same items (`p_c`), per stratum;
  `base = sum_c q_c * p_c` (Cohen's expected agreement), pooled over strata by item count.
- `placebo_excess`: each item was tried against its outcome and either hit or missed, and the host
  also tried it against PLACEBO pairings (the labeller's own items from other clusters, re-paired
  with this item's outcome; Osler 2000's arbitrary levels named on the same days are the classic
  case). `base` is the placebo hit share per stratum, pooled by the real trials. Building the
  placebo pairs is the host's: only the host knows what a re-pairing means.

The interval resamples whole CLUSTERS (items that share evidence, such as one day's), never single
items: an iid resample of correlated items would be too narrow. `scipy.stats.bootstrap` does the
resampling and the percentile interval over the cluster index. `independence_excess` recomputes
both marginals in every resample, so the base's own noise is in the interval; `placebo_excess`
takes each item's placebo counts as fixed, so the placebo pool's noise is not, but the
cluster-to-cluster noise of both rates is.

Invariants:
    - Importing this module loads the standard library only (scipy and numpy load inside the
      functions).
    - Deterministic: the same rows and seed give the same result on every run.
    - Unknown is None, never 0: no items is None; an undefined base, excess or interval is None.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Hashable, Sequence

#: Resamples behind each interval.
N_RESAMPLES = 2000
#: Fewer clusters than this and the resampled distribution is too coarse to bound: no interval.
MIN_CLUSTERS = 5

__all__ = ["MIN_CLUSTERS", "N_RESAMPLES", "Excess", "independence_excess", "placebo_excess"]


@dataclass(frozen=True)
class Excess:
    """A hit rate over the rate luck earns on the same items.

    Attributes:
        n: The items graded (for `placebo_excess`, the real trials).
        clusters: The distinct clusters in the input.
        hit: The observed hit share.
        base: The share luck earns on the same items; None when no placebo pair was tried.
        excess: `hit - base`; None when `base` is.
        lo: The bootstrap interval's lower end on the excess; None with fewer than `min_clusters`
            clusters, or when `base` is None.
        hi: The interval's upper end, None on the same terms.
    """

    n: int
    clusters: int
    hit: float
    base: float | None
    excess: float | None
    lo: float | None
    hi: float | None


def _cluster_interval(stat: Any, k: int, *, level: float, n_resamples: int, seed: int) -> tuple[Any, Any]:
    """The percentile interval of `stat` over `k` clusters resampled with replacement.

    A resample whose statistic is undefined (every drawn cluster untried) makes the interval NaN;
    scipy warns about that, and the callers turn a NaN interval into None, so the warning is
    silenced here and nothing else changes.
    """
    import warnings

    import numpy as np
    from scipy.stats import DegenerateDataWarning, bootstrap

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DegenerateDataWarning)
        res = bootstrap(
            (np.arange(k),),
            stat,
            n_resamples=n_resamples,
            confidence_level=level,
            method="percentile",
            vectorized=True,
            batch=200,
            rng=np.random.default_rng(seed),
        )
    return res.confidence_interval.low, res.confidence_interval.high


def independence_excess(
    cells: Sequence[tuple[Hashable, Hashable, str, str, int]],
    *,
    level: float = 0.95,
    n_resamples: int = N_RESAMPLES,
    seed: int = 0,
    min_clusters: int = MIN_CLUSTERS,
) -> Excess | None:
    """Agreement of a labeller's sides with the outcomes, over the agreement independence earns.

    Args:
        cells: `(cluster, stratum, label, outcome, count)` rows: `cluster` groups items that share
            evidence, `stratum` splits the marginals (they are taken per stratum), `label` the side
            the labeller named, `outcome` the side that happened, `count` >= 0 (a zero row is
            ignored).
        level: The two-sided confidence level of the interval.
        n_resamples: Bootstrap resamples.
        seed: The generator seed.
        min_clusters: Fewer clusters than this and the interval is None.

    Returns:
        None when there are no items. Otherwise an `Excess`: hit is the share of items whose label
        matched the outcome, base the share a labeller with this side mix scores when its labels
        carry no information about the outcome, and lo / hi the interval on the excess.

    Raises:
        ValueError: a negative count. Never raises on degenerate data (one side only, one outcome
            only): the excess is then exactly 0 and the interval collapses onto it.
    """
    import numpy as np

    if any(int(c[4]) < 0 for c in cells):
        raise ValueError("independence_excess: counts must be >= 0")
    rows = [c for c in cells if int(c[4]) > 0]
    if not rows:
        return None
    clusters = sorted({c[0] for c in rows}, key=repr)
    strata = sorted({c[1] for c in rows}, key=repr)
    sides = sorted({c[2] for c in rows} | {c[3] for c in rows})
    ci, si, xi = ({v: i for i, v in enumerate(vs)} for vs in (clusters, strata, sides))
    # counts[cluster, stratum, label, outcome]
    counts = np.zeros((len(clusters), len(strata), len(sides), len(sides)))
    for k, s, label, out, n in rows:
        counts[ci[k], si[s], xi[label], xi[out]] += int(n)

    def _excess(table: Any) -> Any:
        # table[..., stratum, label, outcome] summed over the resampled clusters
        n_s = table.sum(axis=(-2, -1))
        total = n_s.sum(axis=-1)
        q = table.sum(axis=-1)  # per-stratum label counts
        p = table.sum(axis=-2)  # per-stratum outcome counts
        with np.errstate(divide="ignore", invalid="ignore"):
            base_s = np.where(n_s > 0, (q * p).sum(axis=-1) / np.where(n_s > 0, n_s, 1), 0.0)
            hit = np.trace(table, axis1=-2, axis2=-1).sum(axis=-1) / total
            base = base_s.sum(axis=-1) / total
        return hit - base, hit, base

    full = counts.sum(axis=0)
    excess, hit, base = (float(v) for v in _excess(full))
    lo = hi = None
    if len(clusters) >= min_clusters:

        def _stat(idx: Any, axis: int = -1) -> Any:
            return _excess(counts[np.asarray(idx, dtype=int)].sum(axis=-4))[0]

        low, high = _cluster_interval(_stat, len(clusters), level=level, n_resamples=n_resamples, seed=seed)
        lo, hi = float(low), float(high)
    return Excess(n=int(full.sum()), clusters=len(clusters), hit=hit, base=base, excess=excess, lo=lo, hi=hi)


def placebo_excess(
    rows: Sequence[tuple[Hashable, Hashable, int, int, int, int]],
    *,
    level: float = 0.95,
    n_resamples: int = N_RESAMPLES,
    seed: int = 0,
    min_clusters: int = MIN_CLUSTERS,
) -> Excess | None:
    """A labeller's hit share over the hit share its placebo pairings earn.

    Args:
        rows: One `(cluster, stratum, hits, trials, placebo_hits, placebo_trials)` row per item:
            the item's own hits out of its trials (an untried item is `0, 0` and in neither rate,
            but its cluster still counts), then the hits out of trials over its placebo pairings.
            Every count >= 0 and hits <= trials.
        level: The two-sided confidence level of the interval.
        n_resamples: Bootstrap resamples.
        seed: The generator seed.
        min_clusters: Fewer clusters than this and the interval is None.

    Returns:
        None when no item was tried. Otherwise an `Excess`: n = the real trials, hit = their hit
        share, base = the placebo hit share per stratum pooled by real trials over the strata that
        have a placebo trial, lo / hi the interval on the excess. base, excess, lo and hi are None
        when no placebo pair was tried.

    Raises:
        ValueError: a negative count, or hits above trials. Never raises on degenerate data.
    """
    import numpy as np

    for r in rows:
        h, t, ph, pt = (int(v) for v in r[2:6])
        if min(h, t, ph, pt) < 0 or h > t or ph > pt:
            raise ValueError("placebo_excess: counts must be >= 0 with hits <= trials")
    clusters = sorted({r[0] for r in rows}, key=repr)
    strata = sorted({r[1] for r in rows}, key=repr)
    ci, si = ({v: i for i, v in enumerate(vs)} for vs in (clusters, strata))
    # table[cluster, stratum, (hits, trials, placebo_hits, placebo_trials)]
    table = np.zeros((len(clusters), len(strata), 4))
    for r in rows:
        table[ci[r[0]], si[r[1]]] += tuple(int(v) for v in r[2:6])
    full = table.sum(axis=0)
    if full[:, 1].sum() == 0:
        return None

    def _rates(t: Any) -> tuple[Any, Any, Any]:
        # t[..., stratum, 4] summed over the resampled clusters
        held, tried, ph, pt = (t[..., i] for i in range(4))
        with np.errstate(divide="ignore", invalid="ignore"):
            base_s = np.where(pt > 0, ph / np.where(pt > 0, pt, 1), np.nan)
            w = np.where(np.isnan(base_s), 0.0, tried)
            hit = held.sum(axis=-1) / tried.sum(axis=-1)
            base = np.nansum(base_s * w, axis=-1) / w.sum(axis=-1)
        return hit - base, hit, base

    excess, hit, base = (float(v) for v in _rates(full))
    known = not np.isnan(base)
    lo = hi = None
    if known and len(clusters) >= min_clusters:

        def _stat(idx: Any, axis: int = -1) -> Any:
            return _rates(table[np.asarray(idx, dtype=int)].sum(axis=-3))[0]

        low, high = _cluster_interval(_stat, len(clusters), level=level, n_resamples=n_resamples, seed=seed)
        if not (np.isnan(low) or np.isnan(high)):
            lo, hi = float(low), float(high)
    return Excess(
        n=int(full[:, 1].sum()),
        clusters=len(clusters),
        hit=hit,
        base=base if known else None,
        excess=excess if not np.isnan(excess) else None,
        lo=lo,
        hi=hi,
    )
