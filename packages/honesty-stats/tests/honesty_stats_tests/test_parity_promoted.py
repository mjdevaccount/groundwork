"""Numerical parity of the 0.2.0 modules with the implementations they replaced, frozen as a fixture.

The same protocol as `test_parity.py` (its `canon` and `close`, the same tolerance): each family
runs seeded synthetic cases through an implementation namespace. At the move the families ran
against BOTH the earlier implementations and this package and agreed to that tolerance; the
outputs of that run are frozen in `parity_promoted_frozen.json`. Three things were renamed or
reworded on the way and are mapped, not compared, in that run (CHANGELOG 0.2.0): the coverage
reasons say "samples" where they said "snapshots", SPA's `best_config` key is `best_model`, and the
procedures' prose `note`s and the MCS's underpowered reason name models and rows; notes and
reason text are therefore left out of the families. The `[arch]` families skip without the extra.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import importlib.util
import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from honesty_stats import (
    cluster_auc,
    coverage,
    dependence,
    mcs,
    multitest,
    rank,
    sample_weighting,
    snooping,
    trials,
)
from honesty_stats_tests.test_parity import canon, close

if TYPE_CHECKING:
    from collections.abc import Callable

Impl = Any


def _rng(seed: int) -> random.Random:
    return random.Random(seed)


def _sample_weighting(impl: Impl) -> object:
    rng = _rng(11)
    out: list[object] = []
    for n in (1, 5, 40):
        spans = []
        for _ in range(n):
            a = rng.randint(0, 300)
            spans.append((a, a + rng.randint(0, 45)))
        u = impl.avg_uniqueness(spans)
        y = [rng.randint(0, 1) for _ in spans]
        p = [rng.random() for _ in spans]
        out.append([u, impl.effective_n(u), impl.weighted_rate(u, y), impl.weighted_brier(u, p, y)])
    ts = sorted(rng.randint(0, 2000) for _ in range(60))
    out.append([impl.spans_from_timestamps(ts[:5], horizon=30), impl.effective_n_from_timestamps(ts, horizon=45)])
    out.append(impl.uniqueness_by_group([rng.choice(["a", "b", "c", None]) for _ in range(30)]))
    return out


def _coverage(impl: Impl) -> object:
    tz = dt.timezone(dt.timedelta(hours=-5))
    o = dt.datetime(2026, 1, 5, 9, 30, tzinfo=tz)
    c = dt.datetime(2026, 1, 5, 16, 0, tzinfo=tz)

    def at(minutes: int) -> dt.datetime:
        return o + dt.timedelta(minutes=minutes)

    cases: list[dict[str, Any]] = [
        {"expected": 195, "actual": 195, "first_ts": at(0), "last_ts": at(388)},
        {"expected": 195, "actual": 49, "first_ts": at(0), "last_ts": at(96)},
        {"expected": 195, "actual": 128, "first_ts": at(135), "last_ts": at(388)},
        {"expected": 195, "actual": 331, "first_ts": at(0), "last_ts": at(388)},
        {"expected": 195, "actual": 150, "first_ts": at(0), "last_ts": at(388)},
        {"expected": 195, "actual": 176, "first_ts": at(0), "last_ts": at(388), "max_gap_min": 41.9},
        {"expected": 195, "actual": 193, "first_ts": at(2), "last_ts": at(388), "max_gap_min": 2.4},
        {"expected": 195, "actual": 0, "first_ts": None, "last_ts": None},
        {"expected": None, "actual": 195, "first_ts": None, "last_ts": None},
        {"expected": 195, "actual": None, "first_ts": None, "last_ts": None},
        {"expected": 195, "actual": 7, "first_ts": None, "last_ts": None},
    ]
    out: list[object] = []
    for case in cases:
        got = impl.classify(window_open=o, window_close=c, **case)
        out.append({**dataclasses.asdict(got), "usable": got.usable})
    out.append([impl.is_usable(v) for v in (*impl.VERDICTS, None, "")])
    return out


def _tape(rng: random.Random, n_clusters: int, per: int, signal: float) -> tuple[list[float], list[int], list[int]]:
    p: list[float] = []
    y: list[int] = []
    c: list[int] = []
    for k in range(n_clusters):
        for _ in range(per):
            lab = rng.random() < 0.5
            p.append(rng.gauss(signal if lab else 0.0, 1.0))
            y.append(int(lab))
            c.append(k)
    return p, y, c


def _cluster_auc(impl: Impl) -> object:
    rng = _rng(3)
    out = []
    for n_clusters, signal in ((5, 1.0), (12, 0.8), (20, 0.0)):
        p, y, c = _tape(rng, n_clusters, 15, signal)
        out.append(impl.cluster_bootstrap_auc(p, y, c, n_boot=300))
        out.append(impl.cluster_bootstrap_auc(p, y, c, n_boot=300, strata=[k % 3 for k in c]))
    return out


def _trials(impl: Impl) -> object:
    rng = _rng(7)
    base = [rng.gauss(0, 1) for _ in range(120)]
    grids = [
        [[m * b + 0.15 * rng.gauss(0, 1) for b in base] for m in (1.0, 0.67, 1.5, 2.0, 0.3)],
        [[rng.gauss(0, 1) for _ in range(80)] for _ in range(6)],
        [list(base), list(base), [1.0] * 120],
    ]
    return [impl.effective_trials(g) for g in grids]


def _ar1(rng: random.Random, n: int, phi: float) -> list[float]:
    x = [rng.gauss(0.0, 1.0)]
    for _ in range(n - 1):
        x.append(phi * x[-1] + rng.gauss(0.0, 1.0))
    return x


def _rank(impl: Impl) -> object:
    rng = _rng(5)
    out: list[object] = []
    for n in (8, 60, 300):
        xs = [float(rng.randint(0, 9)) for _ in range(n)]
        ys = [x * 0.2 + rng.gauss(0, 1) for x in xs]
        w = [rng.random() for _ in range(n)]
        r = impl.spearman(xs, ys)
        t = impl.corr_tstat(r, n / 2)
        out.append([r, impl.weighted_spearman(xs, ys, w), t, impl.corr_min_n(r), impl.two_sided_p(t, n / 2 - 2)])
    out.append([impl.expected_max_corr(k, 120.0) for k in (1, 7, 40, 1000)])
    out.append([impl.expected_max_z(k) for k in (1, 2, 13, 500)])
    out.append([impl.fisher_z_test(0.3, 103.0, -0.1, 87.5), impl.fisher_z_test(0.05, 40.0, 0.04, 400.0)])
    out.append(impl.qvalues([0.001, None, 0.04, 0.03, 0.5, None, 0.2]))
    return out


def _dependence(impl: Impl) -> object:
    rng = _rng(9)
    out: list[object] = []
    for n, phi in ((12, 0.9), (60, 0.0), (200, 0.5), (500, 0.9)):
        xs = _ar1(rng, n, phi)
        ys = _ar1(rng, n, phi / 2)
        out.append([impl.effective_n_pair(xs, ys, 16), impl.effective_n_mean(xs, 16), impl.optimal_block_length(xs)])
    return out


def _dependence_arch(impl: Impl) -> object:
    rng = _rng(13)
    xs = _ar1(rng, 150, 0.6)
    blocks = [_ar1(rng, 10, 0.4) for _ in range(8)]
    return [impl.stationary_bootstrap_mean_ci(xs, n_boot=400), impl.block_bootstrap_mean_ci(blocks, n_boot=400)]


def _without_note(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != "note"}


def _snooping(impl: Impl) -> object:
    rng = _rng(42)
    out = []
    for specs, t in (([(0.0, 1.0), (0.4, 1.0), (0.0, 1.0)], 80), ([(0.1, 1.0)] * 4, 60)):
        cols = [[rng.gauss(mu, sd) for _ in range(t)] for mu, sd in specs]
        labels = [f"m{i}" for i in range(len(cols))]
        out.append(_without_note(impl.spa_test(cols, labels, n_boot=300)))
        out.append(_without_note(impl.stepm(cols, labels, n_boot=300)))
        out.append(_without_note(impl.model_confidence_set(cols, labels, n_boot=300)))
    return out


def _mcs(impl: Impl) -> object:
    gen = np.random.default_rng(23)
    losses = np.column_stack([gen.normal(m, 0.15, size=240) for m in (-0.2, -0.15, 0.0, 0.3)])
    losses = np.column_stack([losses, losses[:, 0]])
    names = ["a", "b", "c", "d", "a_copy"]
    blocks = np.repeat(np.arange(24), 10)
    out: list[object] = []
    for kw in ({}, {"blocks": blocks}, {"blocks": np.repeat(np.arange(8), 30)}):
        res = impl.mcs(losses, names, n_boot=300, **kw)
        row = dataclasses.asdict(res)
        row["reasons"] = len(row["reasons"])
        out.append(row)
        out.append(_without_note(impl.power_check(res, ["d", "missing"])))
    out.append([impl.arch_block_size(b, 50) for b in (0.3, 1.0, 2.0001, 77.0)])
    return out


FAMILIES: dict[str, Callable[[Impl], object]] = {
    "sample_weighting": _sample_weighting,
    "coverage": _coverage,
    "cluster_auc": _cluster_auc,
    "trials": _trials,
    "rank": _rank,
    "dependence": _dependence,
    "dependence_arch": _dependence_arch,
    "snooping": _snooping,
    "mcs": _mcs,
}
ARCH_FAMILIES = frozenset({"dependence_arch", "snooping", "mcs"})


def current() -> dict[str, Impl]:
    """This package's implementations, under the names the families call."""
    return {
        "sample_weighting": sample_weighting,
        "coverage": coverage,
        "cluster_auc": cluster_auc,
        "trials": trials,
        "rank": SimpleNamespace(**{**vars(rank), "qvalues": multitest.qvalues}),
        "dependence": dependence,
        "dependence_arch": dependence,
        "snooping": snooping,
        "mcs": mcs,
    }


#: The outputs of the move-time run (see the module docstring).
FROZEN_PATH = Path(__file__).parent / "parity_promoted_frozen.json"


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_outputs_match_the_move_time_run(family: str) -> None:
    if family in ARCH_FAMILIES and importlib.util.find_spec("arch") is None:
        pytest.skip("needs the [arch] extra")
    frozen: dict[str, object] = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))
    got = json.loads(json.dumps(canon(FAMILIES[family](current()[family]))))
    assert close(got, frozen[family]) == []
