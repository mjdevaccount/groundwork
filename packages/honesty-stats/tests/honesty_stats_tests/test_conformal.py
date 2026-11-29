"""conformal: coverage near 1 - alpha on an exchangeable stream, a smaller alpha widens the interval,
a thin group is insufficient (never a fake-tight band), and everything is deterministic."""

from __future__ import annotations

import random
from typing import Any

import pytest

from honesty_stats.conformal import (
    SET_MIN_GROUP_N,
    bucketed_report,
    empirical_coverage,
    finite_sample_rank,
    fit_bucketed,
    fit_label_sets,
    interval,
    label_set_coverage,
    nonconformity,
    predict_label_set,
)


def test_nonconformity_is_absolute_error() -> None:
    assert abs(nonconformity(0.7, 1.0) - 0.3) < 1e-12
    assert abs(nonconformity(0.7, 0.0) - 0.7) < 1e-12
    assert nonconformity(-2.0, 3.0) == 5.0


def test_fit_bucketed_groups_and_sorts() -> None:
    rows: list[dict[str, Any]] = [
        {"pred": 0.0, "actual": 0.5, "bucket": "a"},
        {"pred": 0.0, "actual": 0.1, "bucket": "a"},
        {"pred": 0.0, "actual": 0.9, "bucket": "b"},
        {"pred": None, "actual": 0.2, "bucket": "b"},  # skipped (missing pred)
        {"pred": 0.0, "actual": 0.3},  # no label -> "unknown"
        {"pred": 0.0, "actual": 0.4, "bucket": None},  # None label -> "unknown"
        {"pred": 0.0, "actual": 0.6, "bucket": 0},  # a falsy label is its own group
    ]
    out = fit_bucketed(rows)
    assert out["a"] == [0.1, 0.5]
    assert out["b"] == [0.9]
    assert out["unknown"] == [0.3, 0.4]
    assert out[0] == [0.6]


def test_finite_sample_rank_small_n_guard() -> None:
    assert finite_sample_rank(8, 0.10) is None  # alpha = 0.10 needs n >= 9
    assert finite_sample_rank(9, 0.10) == 9
    assert finite_sample_rank(19, 0.05) == 19
    assert finite_sample_rank(18, 0.05) is None
    assert finite_sample_rank(0, 0.10) is None
    assert finite_sample_rank(10, 1.0) is None


def test_a_thin_group_is_insufficient_not_fake_tight() -> None:
    assert interval(0.5, [0.01, 0.02, 0.03, 0.04, 0.05], alpha=0.10) is None
    assert interval(0.5, [], alpha=0.10) is None


def test_interval_uses_the_finite_sample_quantile() -> None:
    resid = [0.9, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.1]  # unsorted on purpose
    assert interval(1.0, resid, alpha=0.10) == (1.0 - 0.9, 1.0 + 0.9)  # k = ceil(10 * 0.9) = 9


def test_a_smaller_alpha_gives_a_wider_interval() -> None:
    resid = [i / 100.0 for i in range(100)]
    loose, tight = interval(0.0, resid, alpha=0.20), interval(0.0, resid, alpha=0.02)
    assert loose is not None and tight is not None
    assert tight[1] - tight[0] > loose[1] - loose[0]


def test_empirical_coverage_counts_and_excludes_none() -> None:
    cov = empirical_coverage([(0.0, 1.0), (0.0, 1.0), (0.0, 0.4), None], [0.5, 0.5, 0.9, 0.5])
    assert cov == {"coverage": pytest.approx(2 / 3), "n": 3, "covered": 2, "n_insufficient": 1}
    assert empirical_coverage([None, None], [0.1, 0.2])["coverage"] is None
    with pytest.raises(ValueError, match="same length"):
        empirical_coverage([None], [])


def _exchangeable_stream(n: int, *, bucket: str, seed: int) -> list[dict[str, Any]]:
    """A stationary stream, actual = pred + iid uniform noise (non-normal on purpose)."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        pred = rng.uniform(-1.0, 1.0)
        rows.append({"pred": pred, "actual": pred + rng.uniform(-0.5, 0.5), "bucket": bucket, "ts": i})
    return rows


def test_coverage_near_one_minus_alpha_on_an_exchangeable_stream() -> None:
    rep = bucketed_report(_exchangeable_stream(600, bucket="a", seed=7), alpha=0.10, cal_frac=0.5)
    assert rep["nominal_coverage"] == 0.9
    cov = rep["held_out_coverage"]
    assert cov is not None and 0.85 <= cov <= 0.97
    rep = bucketed_report(_exchangeable_stream(600, bucket="b", seed=11), alpha=0.05, cal_frac=0.5)
    assert rep["held_out_coverage"] is not None and rep["held_out_coverage"] >= 0.90


def test_the_report_is_per_group_and_deterministic() -> None:
    rows = _exchangeable_stream(300, bucket="a", seed=1) + _exchangeable_stream(300, bucket="b", seed=2)
    r1 = bucketed_report(rows, alpha=0.10, cal_frac=0.5)
    assert r1 == bucketed_report(rows, alpha=0.10, cal_frac=0.5)
    assert {b["bucket"] for b in r1["buckets"]} == {"a", "b"}
    for b in r1["buckets"]:
        assert b["status"] == "ok" and b["point"] is not None
        assert b["lo"] is not None and b["hi"] is not None and b["lo"] < b["hi"]


def test_a_thin_group_in_the_report_is_insufficient() -> None:
    rows = _exchangeable_stream(200, bucket="a", seed=3)
    rows += [{"pred": 0.1, "actual": 0.1, "bucket": "thin", "ts": 999 + i} for i in range(3)]
    thin = next(b for b in bucketed_report(rows)["buckets"] if b["bucket"] == "thin")
    assert thin["status"] == "insufficient" and thin["lo"] is None and thin["width"] is None


def test_report_order_skips_and_a_group_without_a_forecast() -> None:
    rows: list[dict[str, Any]] = [{"pred": 0.0, "actual": 0.1 * i, "bucket": "a"} for i in range(20)]
    rows.append({"pred": 0.0, "actual": None, "bucket": "a"})  # ungraded: no residual, still the latest forecast
    rows.append({"pred": None, "actual": 1.0, "bucket": "a"})  # no forecast: skipped everywhere
    rep = bucketed_report(rows, time_key="ts")  # no row has "ts": input order is trusted
    (a,) = rep["buckets"]
    assert a["n_calibration"] == 20 and a["point"] == 0.0
    assert rep["held_out_n"] == 9  # the test fold: rows 11-21, two of them ungraded or unforecast


def test_a_falsy_group_label_is_one_group_throughout() -> None:
    rows = [{"pred": 0.0, "actual": 0.01 * i, "bucket": 0, "ts": i} for i in range(40)]
    (b,) = bucketed_report(rows)["buckets"]
    assert b["bucket"] == 0 and b["point"] == 0.0 and b["held_out_n"] == 20


def _prob_rows(resid_scale: float) -> list[dict[str, Any]]:
    return [
        {
            "pred": 0.5 + (0.5 - resid_scale) * (1 if i % 2 else -1),
            "actual": 1.0 if i % 2 else 0.0,
            "bucket": "a",
            "ts": i,
        }
        for i in range(60)
    ]


def test_the_interval_is_clipped_to_the_support() -> None:
    assert interval(0.6, [0.05 * i for i in range(1, 20)], alpha=0.10, bounds=(0.0, 1.0)) == (0.0, 1.0)
    lo, hi = interval(0.5, [0.01 * i for i in range(1, 20)], alpha=0.10, bounds=(0.0, 1.0)) or (0.0, 0.0)
    assert round(lo, 2) == 0.32 and round(hi, 2) == 0.68


def test_a_band_spanning_the_whole_support_is_uninformative() -> None:
    b = bucketed_report(_prob_rows(0.5), alpha=0.10, cal_frac=0.5, bounds=(0.0, 1.0))["buckets"][0]
    assert b["status"] == "uninformative" and b["lo"] == 0.0 and b["hi"] == 1.0
    b = bucketed_report(_prob_rows(0.1), alpha=0.10, cal_frac=0.5, bounds=(0.0, 1.0))["buckets"][0]
    assert b["status"] == "ok"
    assert b["lo"] is not None and b["hi"] is not None and b["lo"] >= 0.0 and b["hi"] <= 1.0


def _label_items(n: int, seed: int) -> tuple[list[float], list[int], list[str]]:
    rng = random.Random(seed)
    p = [rng.random() for _ in range(n)]
    return p, [int(rng.random() < q) for q in p], [rng.choice(("g1", "g2")) for _ in range(n)]


def test_label_sets_cover_and_abstain() -> None:
    p, y, g = _label_items(1000, 4)
    fit = fit_label_sets(p, y, g, alpha=0.10)
    assert set(fit["groups"]) == {"g1", "g2"} and fit["pooled"] is not None
    cov = label_set_coverage(p, y, g, fit)
    assert cov is not None and cov >= 0.88
    assert predict_label_set(0.5, "g1", fit) == (0, 1)  # the middle abstains
    assert predict_label_set(0.99, "g1", fit) == (1,)
    assert predict_label_set(0.01, "unseen", fit) == (0,)  # an unseen group uses the pooled quantile


def test_label_sets_fail_closed_and_fall_back() -> None:
    assert fit_label_sets([], [], []) == {"alpha": 0.1, "pooled": None, "groups": {}}
    empty = fit_label_sets([0.5], [1, 0], ["g"])
    assert predict_label_set(0.9, "g", empty) == (0, 1)  # no quantile: total abstention
    p, y, _ = _label_items(SET_MIN_GROUP_N - 1, 5)
    thin = fit_label_sets(p, y, ["g"] * len(p), alpha=0.10)
    assert thin["groups"] == {}  # below the group minimum: pooled only
    assert fit_label_sets([0.9], [1], ["g"], alpha=0.10)["pooled"] == 1.0  # too thin to exclude a label
    # a tiny quantile leaves the raw set empty: the point prediction stands in
    assert predict_label_set(0.6, "g", {"pooled": 0.1}) == (1,)
    assert predict_label_set(0.4, "g", {"pooled": 0.1}) == (0,)
    assert label_set_coverage([], [], [], empty) is None
