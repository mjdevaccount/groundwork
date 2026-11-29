"""Group-conditional (Mondrian) split-conformal prediction: intervals and binary label sets.

Split conformal makes ONE assumption, exchangeability of the calibration and test residuals, and
in return its guarantee holds at finite n: an interval whose radius is the
`ceil((n + 1)(1 - alpha))`-th smallest calibration residual covers the next draw with probability
at least `1 - alpha`, whatever the residuals' shape. At a few hundred points a normal band is not
that; the residuals are rarely normal.

Mondrian: the calibration residuals are grouped by a label and the quantile is taken WITHIN each
group, so coverage holds per group rather than only on average. A group with a heavy tail cannot
borrow a thin-tailed group's radius.

Two guard rails, never a fabricated tight interval:

- `interval` returns None when a group is too thin for the finite-sample quantile to exist
  (`ceil((n + 1)(1 - alpha)) > n`): an honest "insufficient", not a narrow band;
- every report carries its held-out empirical coverage beside the nominal one.

MAPIE and crepes were checked: both wrap a fitted estimator and its calibration fold. These
functions take the residuals or out-of-fold probabilities a caller already has, with the standard
library alone.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Mapping, Sequence
from typing import Any, TypedDict

#: A group with fewer calibration scores than this falls back to the pooled quantile in `fit_label_sets`.
SET_MIN_GROUP_N = 50

#: A row: `{"pred": float, "actual": float, <group key>: label, <time key>: sortable}`.
Row = Mapping[str, Any]


class Coverage(TypedDict):
    """Realised coverage of a batch of intervals (`empirical_coverage`).

    Attributes:
        coverage: Covered / scored; None when nothing was scorable.
        n: Intervals scored.
        covered: Outcomes inside their interval.
        n_insufficient: Intervals that were None (no claim to test), left out of `n`.
    """

    coverage: float | None
    n: int
    covered: int
    n_insufficient: int


class GroupReport(TypedDict):
    """One group of a `bucketed_report`.

    Attributes:
        bucket: The group label.
        n_calibration: The group's residuals.
        point: The group's latest forecast; None when it has none.
        lo: The live interval's lower end; None when insufficient.
        hi: Its upper end; None when insufficient.
        width: `hi - lo`; None when insufficient.
        status: `ok`; `insufficient` (no interval); `uninformative` (the interval spans the whole
            support, so it excludes no outcome: an abstention, not a range).
        held_out_coverage: The group's held-out coverage; None when nothing was scorable.
        held_out_n: Held-out intervals scored.
    """

    bucket: Hashable
    n_calibration: int
    point: float | None
    lo: float | None
    hi: float | None
    width: float | None
    status: str
    held_out_coverage: float | None
    held_out_n: int


class Report(TypedDict):
    """What `bucketed_report` returns: nominal and realised coverage side by side.

    Attributes:
        alpha: The miscoverage level.
        nominal_coverage: `1 - alpha`, rounded to 4 places.
        cal_frac: The calibration fold's share.
        n: Rows in.
        cal_n: Rows in the calibration fold.
        test_n: Rows in the test fold.
        buckets: One `GroupReport` per group, sorted by the label's string form.
        held_out_coverage: Held-out coverage over every group; None when nothing was scorable.
        held_out_n: Held-out intervals scored.
        held_out_insufficient: Held-out points with no interval.
    """

    alpha: float
    nominal_coverage: float
    cal_frac: float
    n: int
    cal_n: int
    test_n: int
    buckets: list[GroupReport]
    held_out_coverage: float | None
    held_out_n: int
    held_out_insufficient: int


class LabelSetFit(TypedDict):
    """Fitted label-set quantiles (`fit_label_sets`); plain JSON, so it can be stored and read back.

    Attributes:
        alpha: The miscoverage level.
        pooled: The pooled quantile; None for an empty fit (every set is then `(0, 1)`).
        groups: Per-group quantiles, for groups with at least `SET_MIN_GROUP_N` scores.
    """

    alpha: float
    pooled: float | None
    groups: dict[str, float]


def nonconformity(pred: float, actual: float) -> float:
    """Return the absolute error, the nonconformity score of a real-valued forecast.

    For a probability scored against a 0/1 outcome it is `|p - y|`, which makes the resulting
    interval a set of labels (those whose value lands inside it).
    """
    return abs(float(actual) - float(pred))


def _group(row: Row, key: str) -> Hashable:
    label: Hashable = row.get(key, "unknown")
    return "unknown" if label is None else label


def fit_bucketed(rows: Sequence[Row], bucket_key: str = "bucket") -> dict[Hashable, list[float]]:
    """Return each group's nonconformity residuals, sorted ascending.

    Rows missing `pred` or `actual` are skipped; a row with no group label (or a None one) falls in
    `"unknown"`.

    Args:
        rows: `{"pred", "actual", <bucket_key>}` rows.
        bucket_key: The key of the group label.
    """
    buckets: dict[Hashable, list[float]] = {}
    for r in rows:
        pred, actual = r.get("pred"), r.get("actual")
        if pred is None or actual is None:
            continue
        buckets.setdefault(_group(r, bucket_key), []).append(nonconformity(pred, actual))
    for resid in buckets.values():
        resid.sort()
    return buckets


def finite_sample_rank(n: int, alpha: float) -> int | None:
    """Return the 1-indexed rank `k = ceil((n + 1)(1 - alpha))` of the residual that is the radius.

    Returns:
        k, or None when `k > n` (the quantile of n residuals is infinite, so no finite interval
        attains the guarantee: alpha = 0.10 needs n >= 9, alpha = 0.05 needs n >= 19), when
        `n <= 0`, or when alpha is outside (0, 1).
    """
    if n <= 0 or not 0.0 < alpha < 1.0:
        return None
    k = math.ceil((n + 1) * (1.0 - alpha))
    return k if k <= n else None


def interval(
    point: float, cal_residuals: Sequence[float], alpha: float = 0.10, bounds: tuple[float, float] | None = None
) -> tuple[float, float] | None:
    """Return the split-conformal interval around `point` at miscoverage `alpha`.

    The radius q is the k-th smallest residual, `k = ceil((n + 1)(1 - alpha))`; the interval
    `(point - q, point + q)` is intersected with `bounds` when the target has a known support.
    Clipping to the support never costs coverage (the outcome cannot land outside it).

    Args:
        point: The forecast.
        cal_residuals: The group's calibration residuals, in any order.
        alpha: The miscoverage level.
        bounds: The target's support, or None.

    Returns:
        `(lo, hi)`, or None when the group is too thin for the quantile to exist.
    """
    k = finite_sample_rank(len(cal_residuals), alpha)
    if k is None:
        return None
    q = sorted(cal_residuals)[k - 1]
    lo, hi = float(point) - q, float(point) + q
    if bounds is not None:
        lo, hi = max(lo, bounds[0]), min(hi, bounds[1])
    return (lo, hi)


def empirical_coverage(intervals: Sequence[tuple[float, float] | None], actuals: Sequence[float]) -> Coverage:
    """Return the realised coverage of `intervals` against their outcomes.

    An outcome is covered when `lo <= actual <= hi`. A None interval made no claim, so it is left
    out and counted in `n_insufficient`: high coverage over a few scorable points cannot hide
    behind mostly-None output.

    Raises:
        ValueError: Sequences of different lengths.
    """
    if len(intervals) != len(actuals):
        raise ValueError("intervals and actuals must be the same length")
    covered = scored = insufficient = 0
    for iv, a in zip(intervals, actuals, strict=True):
        if iv is None:
            insufficient += 1
            continue
        scored += 1
        covered += iv[0] <= float(a) <= iv[1]
    return {
        "coverage": (covered / scored) if scored else None,
        "n": scored,
        "covered": covered,
        "n_insufficient": insufficient,
    }


def _held_out(
    test_fold: Sequence[Row],
    cal: dict[Hashable, list[float]],
    bucket_key: str,
    alpha: float,
    bounds: tuple[float, float] | None,
) -> tuple[dict[Hashable, list[tuple[float, float] | None]], dict[Hashable, list[float]]]:
    ivs: dict[Hashable, list[tuple[float, float] | None]] = {}
    acts: dict[Hashable, list[float]] = {}
    for r in test_fold:
        pred, actual = r.get("pred"), r.get("actual")
        if pred is None or actual is None:
            continue
        b = _group(r, bucket_key)
        ivs.setdefault(b, []).append(interval(float(pred), cal.get(b, []), alpha, bounds))
        acts.setdefault(b, []).append(float(actual))
    return ivs, acts


def bucketed_report(
    rows: Sequence[Row],
    *,
    alpha: float = 0.10,
    cal_frac: float = 0.5,
    bucket_key: str = "bucket",
    time_key: str | None = "ts",
    bounds: tuple[float, float] | None = None,
) -> Report:
    """Return the end-to-end Mondrian split-conformal report: live intervals and held-out coverage.

    The rows are sorted by `time_key` when every row has one, else taken in input order (oldest
    first). Per group:

    1. the LIVE interval around the group's latest forecast, from ALL of the group's residuals
       (every graded row is in the past of a forecast made now);
    2. the HELD-OUT coverage: the rows split chronologically into an older calibration fold
       (`cal_frac`) and a newer test fold; each test point's interval uses only calibration
       residuals of its own group, and coverage is the realised hit rate. That is the leakage-free
       check that the nominal `1 - alpha` is attained.

    Args:
        rows: `{"pred", "actual", <bucket_key>, <time_key>}` rows.
        alpha: The miscoverage level.
        cal_frac: The calibration fold's share of the rows.
        bucket_key: The key of the group label.
        time_key: The key rows are ordered by, or None to trust the input order.
        bounds: The target's support, or None.
    """
    ordered = list(rows)
    if time_key is not None and all(r.get(time_key) is not None for r in ordered):
        ordered = sorted(ordered, key=lambda r: r[time_key])
    split = round(len(ordered) * cal_frac)
    cal_fold, test_fold = ordered[:split], ordered[split:]
    ivs, acts = _held_out(test_fold, fit_bucketed(cal_fold, bucket_key), bucket_key, alpha, bounds)

    full = fit_bucketed(ordered, bucket_key)
    latest: dict[Hashable, float] = {}
    for r in ordered:  # oldest first, so the last write per group is its current forecast
        if (pred := r.get("pred")) is not None:
            latest[_group(r, bucket_key)] = float(pred)

    out: list[GroupReport] = []
    for b in sorted(full, key=str):
        point = latest.get(b)
        iv = interval(point, full[b], alpha, bounds) if point is not None else None
        cov = empirical_coverage(ivs.get(b, []), acts.get(b, []))
        status = "insufficient"
        if iv is not None:
            spans_all = bounds is not None and iv[0] <= bounds[0] and iv[1] >= bounds[1]
            status = "uninformative" if spans_all else "ok"
        out.append(
            {
                "bucket": b,
                "n_calibration": len(full[b]),
                "point": point,
                "lo": iv[0] if iv is not None else None,
                "hi": iv[1] if iv is not None else None,
                "width": (iv[1] - iv[0]) if iv is not None else None,
                "status": status,
                "held_out_coverage": cov["coverage"],
                "held_out_n": cov["n"],
            }
        )

    overall = empirical_coverage([iv for b in ivs for iv in ivs[b]], [a for b in acts for a in acts[b]])
    return {
        "alpha": alpha,
        "nominal_coverage": round(1.0 - alpha, 4),
        "cal_frac": cal_frac,
        "n": len(ordered),
        "cal_n": len(cal_fold),
        "test_n": len(test_fold),
        "buckets": out,
        "held_out_coverage": overall["coverage"],
        "held_out_n": overall["n"],
        "held_out_insufficient": overall["n_insufficient"],
    }


# Binary LABEL SETS: the same machinery, a different target. Instead of an interval around a
# forecast, the SET of plausible {0, 1} labels for a classifier's P(1): (1,) = confident 1,
# (0,) = confident 0, (0, 1) = ABSTAIN. The nonconformity of label y under probability p is
# 1 - p(y). Calibration scores should be OUT-OF-FOLD predictions (cross-conformal), so every score
# is out of sample. A thin group falls back to the pooled quantile, and a missing fit fails CLOSED
# into (0, 1): total abstention, never false confidence.


def _set_qhat(scores: Sequence[float], alpha: float) -> float:
    k = finite_sample_rank(len(scores), alpha)
    if k is None:
        return 1.0  # too thin to ever exclude a label at this alpha: every label conforms
    return sorted(scores)[k - 1]


def fit_label_sets(p: Sequence[float], y: Sequence[int], groups: Sequence[str], alpha: float = 0.10) -> LabelSetFit:
    """Fit per-group and pooled label-set quantiles from out-of-fold probabilities.

    Args:
        p: P(label 1) per item.
        y: Each item's label, 0 or 1.
        groups: Each item's group.
        alpha: The miscoverage level.

    Returns:
        The `LabelSetFit`; empty or misaligned input gives `pooled = None`, so every set abstains.
    """
    if not p or len(p) != len(y) or len(p) != len(groups):
        return {"alpha": alpha, "pooled": None, "groups": {}}
    scores = [1.0 - (pi if yi == 1 else 1.0 - pi) for pi, yi in zip(p, y, strict=True)]
    by_g: dict[str, list[float]] = {}
    for s, g in zip(scores, groups, strict=True):
        by_g.setdefault(str(g), []).append(s)
    gq = {g: _set_qhat(ss, alpha) for g, ss in by_g.items() if len(ss) >= SET_MIN_GROUP_N}
    return {"alpha": alpha, "pooled": _set_qhat(scores, alpha), "groups": gq}


def predict_label_set(p: float, group: str, conf: Mapping[str, Any]) -> tuple[int, ...]:
    """Return the conformal label set of one prediction: `(0,)`, `(1,)` or `(0, 1)` (abstain).

    Args:
        p: P(label 1).
        group: The item's group; a group without its own quantile uses the pooled one.
        conf: A `LabelSetFit`, or the same keys read back from storage.

    Returns:
        The set. A set that comes out empty (possible at finite n) falls back to the point
        prediction, never "no label"; a fit with no quantile abstains.
    """
    q = (conf.get("groups") or {}).get(str(group), conf.get("pooled"))
    if q is None:
        return (0, 1)
    out = []
    if p <= q:  # the nonconformity of label 0 is 1 - (1 - p) = p
        out.append(0)
    if 1.0 - p <= q:
        out.append(1)
    if not out:
        return (1,) if p >= 0.5 else (0,)
    return tuple(out)


def label_set_coverage(
    p: Sequence[float], y: Sequence[int], groups: Sequence[str], conf: Mapping[str, Any]
) -> float | None:
    """Return the share of items whose label is in its set; compare with `1 - alpha`. None when empty."""
    if not p:
        return None
    hit = sum(1 for pi, yi, g in zip(p, y, groups, strict=True) if yi in predict_label_set(pi, g, conf))
    return hit / len(p)


__all__ = [
    "SET_MIN_GROUP_N",
    "Coverage",
    "GroupReport",
    "LabelSetFit",
    "Report",
    "Row",
    "bucketed_report",
    "empirical_coverage",
    "finite_sample_rank",
    "fit_bucketed",
    "fit_label_sets",
    "interval",
    "label_set_coverage",
    "nonconformity",
    "predict_label_set",
]
