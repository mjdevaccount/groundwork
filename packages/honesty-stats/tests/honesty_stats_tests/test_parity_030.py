"""Numerical parity of the 0.3.0 additions with the implementations they replaced, frozen as a fixture.

The protocol of `test_parity.py` (its `canon` and `close`, the same tolerance). At the move each
family below ran against BOTH the earlier implementations, adapted to these signatures, and this
package. Every structure, count, flag and decision agreed exactly; every number agreed to the
precision the earlier implementation reported it at (most of them rounded their results to 4 or 6
places, which this package does not), and the unrounded ones (the log-likelihood ratios, the
quantiles, the Harvey-Liu counts) bit for bit, except where this package departs on purpose (the
CHANGELOG 0.3.0 list: `sentinel_bar`'s resample index, `mean_pairwise_rho`'s unmeasured pairs,
`min_trl_count` and `psr_persistence` returning None for unknown). This package's outputs of that
run, departures included, are frozen in `parity_030_frozen.json`. Renamed on the way (CHANGELOG
0.3.0): the SPRT's `futile` / `earning` are `accept_h0` / `accept_h1`; the lift's `hit_rate` is
`rate`, its `ci_lo` / `ci_hi` are `lo` / `hi`.

Regenerate only for a deliberate change: `json.dump({f: canon(fn(current())) for f, fn in
FAMILIES.items()}, ...)`, one family per line.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from honesty_stats import basic, proportions, rank, separation, sequential, sharpe, trials
from honesty_stats_tests.test_parity import canon, close

if TYPE_CHECKING:
    from collections.abc import Callable

Impl = Any

#: The SPRT the families run: H1 wins 60% of paired comparisons, both error rates 0.10, 8 trials first.
SPRT = {"p1": 0.60, "alpha": 0.10, "beta": 0.10, "min_n": 8}


def _sequential(impl: Impl) -> object:
    rng = random.Random(301)
    counts = [(0, 0), (3, 2), (5, 2), (2, 9), (12, 3), (20, 20), (14, 26), (31, 9), (0, 7), (7, 0)]
    counts += [(rng.randint(0, 60), rng.randint(0, 60)) for _ in range(25)]
    out: list[object] = [[impl.sprt_llr(w, f, p1) for p1 in (0.55, 0.6, 0.7)] for w, f in counts]
    out.append([impl.sprt(w, f, **SPRT) for w, f in counts])
    out.append([impl.mde_rate(n) for n in (0, 1, 2, 3, 8, 15, 40, 400)])
    out.append([impl.look_reached(n, (50, 100, 200)) for n in (0, 49, 50, 99, 100, 150, 200, 999)])
    for n, drift in ((1, 0.0), (12, -0.4), (60, 0.0), (80, -0.15), (120, 0.3)):
        xs = [rng.gauss(drift, 1.0) for _ in range(n)]
        out.append([impl.cusum_below(xs, target, sigma, k) for target, sigma, k in ((0.0, 1.0, 0.5), (0.2, 0.8, 0.25))])
    out.append(impl.cusum_below([0.1, -0.3], 0.0, 0.0, 0.5))
    return out


def _proportions(impl: Impl) -> object:
    rng = random.Random(302)
    out: list[object] = []
    for _ in range(30):
        n, base_n = rng.randint(1, 400), rng.randint(1, 2000)
        out.append(
            impl.two_prop_lift(
                rng.randint(0, n), n, rng.randint(0, base_n), base_n, alpha=rng.choice((0.05, 0.1, 0.0125))
            )
        )
    out.extend(impl.two_prop_lift(*c) for c in ((0, 0, 3, 10), (3, 10, 0, 0), (0, 10, 0, 20), (10, 10, 20, 20)))
    out.append([impl.z_two_sided(a) for a in (0.5, 0.1, 0.05, 0.01, 0.05 / 7.3)])
    for n in (1, 3, 40):
        lifts = [rng.gauss(0.0, 0.05) for _ in range(n)]
        out.append([impl.sentinel_bar(lifts), impl.sentinel_bar(lifts, pctile=50.0, boot=200, seed="other")])
    out.append(impl.sentinel_bar([]))
    return out


def _separation(impl: Impl) -> object:
    rng = random.Random(303)
    groups: dict[str, tuple[list[float], list[float]]] = {}
    for i, (n_pos, n_neg, gap) in enumerate(((30, 40, 0.8), (25, 25, 0.0), (12, 60, -0.5), (1, 9, 1.0), (0, 5, 0.0))):
        groups[f"f{i}"] = ([rng.gauss(gap, 1.0) for _ in range(n_pos)], [rng.gauss(0.0, 1.0) for _ in range(n_neg)])
    groups["ties"] = ([1.0, 2.0, 2.0, 3.0], [2.0, 2.0, 1.0, 1.0, 0.0])
    groups["flat"] = ([1.0, 1.0, 1.0], [1.0, 1.0])
    return [impl.separate(k, *v) for k, v in groups.items()] + [[s.feature for s in impl.rank_features(groups)]]


def _walk_forward(impl: Impl) -> object:
    rng = random.Random(304)
    out: list[object] = []
    for n_sessions, per, ic in ((40, 12, 0.3), (40, 12, 0.0), (6, 30, 0.5), (20, 4, 0.4), (64, 9, -0.2)):
        pairs, keys = [], []
        for s in range(n_sessions):
            for _ in range(per):
                x = rng.gauss(0.0, 1.0)
                pairs.append((round(x, 2), ic * x + rng.gauss(0.0, 1.0)))
                keys.append(f"d{s:03d}")
        out.append(impl.walk_forward_ic(pairs, keys))
        out.append(impl.walk_forward_ic(pairs, keys, n_folds=5, embargo=2))
    out.append(impl.walk_forward_ic([(1.0, 2.0)], ["a", "b"]))
    out.append(impl.walk_forward_ic([(float(i % 3), float(i)) for i in range(80)], [f"d{i // 10}" for i in range(80)]))
    return out


def _trials_rho(impl: Impl) -> object:
    rng = random.Random(305)
    out: list[object] = []
    for n_variants, n_sessions, share in ((5, 60, 0.7), (3, 10, 0.9), (2, 4, 0.5), (8, 120, 0.2)):
        base = [rng.random() < 0.5 for _ in range(n_sessions)]
        vectors = {
            f"v{i}": [
                (f"s{s}", base[s] if rng.random() < share else rng.random() < 0.5)
                for s in range(n_sessions)
                if rng.random() < 0.8
            ]
            for i in range(n_variants)
        }
        rho = impl.mean_pairwise_rho(vectors)
        out.append([rho, impl.effective_trials_from_rho(n_variants, rho)])
    out.append(impl.mean_pairwise_rho({"a": [("s1", True), ("s2", False)], "b": [("s1", True), ("s2", True)]}))
    out.append(
        [
            impl.effective_trials_from_rho(n, r)
            for n, r in ((0, 0.5), (1, 0.5), (5, None), (5, -0.2), (5, 1.4), (30, 0.51))
        ]
    )
    return out


def _track_record(impl: Impl) -> object:
    rng = random.Random(306)
    out: list[object] = []
    for n, mu in ((2, 0.1), (3, 0.2), (25, -0.1), (60, 0.05), (90, 0.3)):
        rs = [rng.gauss(mu, 1.0) for _ in range(n)]
        out.append([impl.psr_persistence(rs), impl.psr_persistence(rs, 0.8), impl.drawdown(rs)])
    for sr, g3, g4 in (
        (0.3, 0.0, 3.0),
        (0.05, -0.5, 6.0),
        (0.0, 0.0, 3.0),
        (-0.2, 0.0, 3.0),
        (1.2, 0.0, 3.0),
        (2.0, 2.5, 3.0),
    ):
        out.append(impl.min_trl_count(sr, floor=30, g3=g3, g4=g4))
    out.append(impl.drawdown([1.0]))
    return out


FAMILIES: dict[str, Callable[[Impl], object]] = {
    "sequential": _sequential,
    "proportions": _proportions,
    "separation": _separation,
    "walk_forward": _walk_forward,
    "trials_rho": _trials_rho,
    "track_record": _track_record,
}


def current() -> Impl:
    """This package's implementations, under the names the families call."""
    return SimpleNamespace(
        **{k: getattr(m, k) for m in (sequential, proportions, separation) for k in m.__all__},
        walk_forward_ic=rank.walk_forward_ic,
        mean_pairwise_rho=trials.mean_pairwise_rho,
        effective_trials_from_rho=trials.effective_trials_from_rho,
        psr_persistence=sharpe.psr_persistence,
        min_trl_count=sharpe.min_trl_count,
        drawdown=basic.drawdown,
    )


#: The outputs of the move-time run (see the module docstring).
FROZEN_PATH = Path(__file__).parent / "parity_030_frozen.json"


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_outputs_match_the_move_time_run(family: str) -> None:
    frozen: dict[str, object] = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))
    got = json.loads(json.dumps(canon(FAMILIES[family](current()))))
    assert close(got, frozen[family]) == []
