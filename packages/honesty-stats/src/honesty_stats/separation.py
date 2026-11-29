"""How far apart one feature's values sit in two labelled groups: no model, no fit.

- `cohens_d`: the signed standardised mean difference, pooled standard deviation.
- `separate`: one feature's group sizes, means, rank AUC and Cohen's d.
- `rank_features`: every feature scored, the most separating first.

Two scores, both direction-aware so a separating feature also says which way to threshold it: the
rank AUC, `P(a positive-group value ranks above a negative-group value)` with ties counting half
(`cluster_auc.auc`, the Mann-Whitney statistic; 0.5 is no separation and below it the feature points
the other way), and Cohen's d. This is DISCOVERY: a feature it ranks first has been chosen from many,
and still has to pass a deflated or cross-validated test before it means anything.

`scipy.stats.mannwhitneyu` and `sklearn.metrics.roc_auc_score` were checked: the AUC is the one in
`cluster_auc` (one definition in the package), and scikit-learn is a fitting library this package
does not depend on. No numpy or scipy function computes Cohen's d.

Invariants:
    - Importing this module loads numpy (through `cluster_auc`) and the standard library.
    - A value that is not finite makes that feature's scores unknown (None), never a number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from honesty_stats.cluster_auc import auc

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True)
class Separation:
    """One feature's separation of a positive group from a negative one.

    Attributes:
        feature: The feature's name.
        n_pos: Values in the positive group.
        n_neg: Values in the negative group.
        mean_pos: The positive group's mean; None when it is empty or holds a non-finite value.
        mean_neg: The negative group's mean, likewise.
        auc: The rank AUC of positive against negative, in [0, 1]; None when a group is empty or a
            value is not finite.
        cohens_d: The signed standardised mean difference (positive minus negative); None as
            `cohens_d` returns it.
        strength: `|auc - 0.5|`, the order `rank_features` sorts by; None when `auc` is.
    """

    feature: str
    n_pos: int
    n_neg: int
    mean_pos: float | None
    mean_neg: float | None
    auc: float | None
    cohens_d: float | None
    strength: float | None


def _finite(xs: Sequence[float]) -> bool:
    return all(map(math.isfinite, xs))


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if len(xs) and _finite(xs) else None


def cohens_d(pos: Sequence[float], neg: Sequence[float]) -> float | None:
    """Return Cohen's d, `(mean_pos - mean_neg) / pooled_sd`, the pooled variance weighted by `n - 1`.

    Args:
        pos: The positive group's values.
        neg: The negative group's values.

    Returns:
        The signed difference, or None when a group has fewer than 2 values, the pooled variance is
        not positive, or a value is not finite.
    """
    n_pos, n_neg = len(pos), len(neg)
    if n_pos < 2 or n_neg < 2 or not (_finite(pos) and _finite(neg)):
        return None
    mp, mn = sum(pos) / n_pos, sum(neg) / n_neg
    vp = sum((x - mp) ** 2 for x in pos) / (n_pos - 1)
    vn = sum((x - mn) ** 2 for x in neg) / (n_neg - 1)
    pooled = ((n_pos - 1) * vp + (n_neg - 1) * vn) / (n_pos + n_neg - 2)
    if pooled <= 0:
        return None
    return (mp - mn) / math.sqrt(pooled)


def separate(feature: str, pos: Sequence[float], neg: Sequence[float]) -> Separation:
    """Score one feature's separation of the positive values from the negative ones.

    Args:
        feature: The feature's name, carried into the result.
        pos: Its values in the positive group.
        neg: Its values in the negative group.

    Returns:
        The separation. Never raises.
    """
    a: float | None = None
    if len(pos) and len(neg) and _finite(pos) and _finite(neg):
        scores = np.asarray([*pos, *neg], dtype=np.float64)
        labels = np.asarray([1] * len(pos) + [0] * len(neg), dtype=np.int_)
        a = auc(scores, labels)
    return Separation(
        feature=feature,
        n_pos=len(pos),
        n_neg=len(neg),
        mean_pos=_mean(pos),
        mean_neg=_mean(neg),
        auc=a,
        cohens_d=cohens_d(pos, neg),
        strength=abs(a - 0.5) if a is not None else None,
    )


def rank_features(groups: Mapping[str, tuple[Sequence[float], Sequence[float]]]) -> list[Separation]:
    """Score every feature and return them most separating first.

    Args:
        groups: Feature name to `(positive values, negative values)`.

    Returns:
        One separation per feature, by `strength` descending; a feature whose strength is unknown
        sorts last. Ties keep the mapping's order.
    """
    seps = [separate(name, pos, neg) for name, (pos, neg) in groups.items()]
    return sorted(seps, key=lambda s: -1.0 if s.strength is None else s.strength, reverse=True)


__all__ = ["Separation", "cohens_d", "rank_features", "separate"]
