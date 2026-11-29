"""Numerical parity with the implementations these modules replaced, frozen as a fixture.

Each family below runs a fixed set of seeded synthetic cases through an implementation namespace
and returns every output. At the move the families were run against BOTH the earlier
implementations and this package, and every output of every family was equal bit for bit (the
weighted Brier score against scikit-learn's `brier_score_loss`, which it replaced, included). The
outputs of that run are frozen in `parity_frozen.json`, so a later change to any of these numbers
(a refactor, a library upgrade) turns this file red instead of moving a stored result quietly.
Structure, integers, booleans and strings must match exactly; floats to a relative 1e-8 (absolute
1e-12 near zero). That band is the drift between the oldest and newest supported scipy:
`t.ppf(0.975, 56)` is 2.0032407175 on scipy 1.11 and 2.0032407188 on 1.18, 7e-10 apart. A digest
of floats rounded to nine places was tried first and failed there, one value on a rounding
boundary. Regenerate the fixture only for a deliberate change:
`json.dump({f: canon(fn(current()[f])) for f, fn in FAMILIES.items()}, ...)`, one family per line.
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from honesty_stats import agreement, basic, conformal, multitest, pbo, purged_cv, sharpe
from honesty_stats.forecast import score, skill, walk

Impl = Any


def canon(obj: object) -> object:  # noqa: PLR0911 - one return per JSON shape
    """A JSON-ready form of `obj`: dataclasses as dicts, keys sorted, a non-finite float as its repr."""
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return repr(obj)
        return 0.0 if obj == 0 else obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return canon(dataclasses.asdict(obj))
    if isinstance(obj, Mapping):
        return {str(k): canon(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if isinstance(obj, (list, tuple)):
        return [canon(v) for v in obj]
    raise TypeError(type(obj))


def close(got: object, want: object, path: str = "") -> list[str]:
    """The paths where `got` departs from `want` (both `canon` forms); empty when they agree."""
    if isinstance(want, float) and isinstance(got, (int, float)) and not isinstance(got, bool):
        return [] if math.isclose(got, want, rel_tol=1e-8, abs_tol=1e-12) else [f"{path}: {got!r} != {want!r}"]
    if isinstance(want, dict) and isinstance(got, dict):
        if got.keys() != want.keys():
            return [f"{path}: keys {sorted(got)} != {sorted(want)}"]
        return [d for k in want for d in close(got[k], want[k], f"{path}/{k}")]
    if isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            return [f"{path}: length {len(got)} != {len(want)}"]
        return [d for i, (g, w) in enumerate(zip(got, want, strict=True)) for d in close(g, w, f"{path}[{i}]")]
    return [] if type(got) is type(want) and got == want else [f"{path}: {got!r} != {want!r}"]


def _basic(impl: Impl) -> object:
    rng = random.Random(101)
    out: list[object] = []
    for n in (1, 2, 5, 9, 30, 101, 865):
        for k in sorted({0, 1, n // 3, n // 2, n - 1, n}):
            for z in (1.28, 1.645, 1.96, 2.576):
                out.append(impl.wilson(k, n, z))
    for n in (1, 2, 3, 10, 57, 400):
        p = [rng.random() for _ in range(n)]
        y = [rng.randint(0, 1) for _ in range(n)]
        w = [rng.random() + 0.01 for _ in range(n)]
        xs = [rng.gauss(0.02, 0.9) for _ in range(n)]
        ys = [rng.uniform(-3, 3) for _ in range(n)]
        out += [impl.brier(p, y), impl.brier(p, y, w), impl.mean_t_ci(xs), impl.mean_t_ci(xs, 0.8)]
        out += [impl.mean_sd(xs), impl.sharpe(xs), impl.sharpe(xs, ddof=0)]
        out += [impl.ols_slope(xs, ys), impl.ols_slope(xs, ys, min_n=3, min_sxx=1e-12)]
    return out


def _sharpe(impl: Impl) -> object:
    rng = random.Random(202)
    out: list[object] = []
    for _ in range(60):
        n = rng.randint(2, 300)
        series = [rng.gauss(0.03, 0.4) + (rng.expovariate(3.0) if rng.random() < 0.3 else 0.0) for _ in range(n)]
        trials = [rng.gauss(0.0, 0.1) for _ in range(rng.randint(1, 40))]
        sr = impl.sharpe(series)
        g3, g4 = impl.skew_kurt(series)
        out += [sr, g3, g4, impl.expected_max_sharpe(trials), impl.expected_max_sharpe(trials, n_trials=7)]
        out.append(impl.gate_candidate(series, trials))
        if sr is not None:
            out += [
                impl.sharpe_se(sr, float(n), g3, g4),
                impl.psr(sr, float(n), 0.05, g3, g4),
                impl.deflated_sharpe(sr, float(n) * 0.7, trials, n_trials=None, g3=g3, g4=g4),
                impl.min_trl_psr(sr, sr / 3.0, alpha=0.1, g3=g3, g4=g4),
            ]
        out.append(impl.sr0_from_variance(rng.random() * 0.05, rng.randint(1, 500)))
    return out


def _purged_cv(impl: Impl) -> object:
    rng = random.Random(303)
    out: list[object] = []
    for n_groups in range(1, 9):
        for k in range(n_groups + 2):
            out += [impl.num_paths(n_groups, k), impl.num_splits(n_groups, k), impl.cpcv_splits(n_groups, k)]
    for _ in range(40):
        n_groups = rng.randint(2, 6)
        group_of, spans, t = [], [], 0
        for g in range(n_groups):
            for _ in range(rng.randint(0, 6)):
                t += rng.randint(1, 40)
                group_of.append(g)
                spans.append((t, t + rng.randint(0, 60)))
        k = rng.randint(1, n_groups)
        embargo = rng.choice((0, 15, 30, 120))
        out.append(impl.make_folds(group_of, spans, n_groups, k, embargo))
        train = list(enumerate(spans))
        test = spans[: len(spans) // 3]
        out += [impl.purge_train(train, test), impl.embargo_train(train, test, embargo)]
    return out


def _pbo(impl: Impl) -> object:
    rng = random.Random(404)
    out: list[object] = []
    for _ in range(12):
        t, n = rng.randint(4, 60), rng.randint(1, 6)
        matrix = [[rng.gauss(0.01 * j, 1.0) for j in range(n)] for _ in range(t)]
        if n > 1 and rng.random() < 0.4:
            for row in matrix:
                row[0] = 0.5  # a flat column: its Sharpe ratio is undefined in every split
        for s in (2, 4, 5, 6):
            out.append(impl.cscv_pbo(matrix, s, embargo_rows=rng.choice((0, 0, 1, 2))))
    out.append(impl.cscv_pbo([], 4))
    return out


def _conformal(impl: Impl) -> object:
    rng = random.Random(505)
    out: list[object] = []
    for _ in range(8):
        rows: list[dict[str, Any]] = []
        for i in range(rng.randint(5, 200)):
            pred = rng.random()
            row: dict[str, Any] = {"pred": pred, "actual": float(rng.random() < pred), "ts": rng.random()}
            if rng.random() > 0.05:
                row["bucket"] = rng.choice(("a", "b", "c"))
            if i % 17 == 0:
                row["pred"] = None
            rows.append(row)
        for alpha in (0.05, 0.1, 0.3):
            out.append(impl.bucketed_report(rows, alpha=alpha, cal_frac=0.6, bounds=(0.0, 1.0)))
        out.append(impl.bucketed_report(rows, alpha=0.2, time_key=None))
        p = [rng.random() for _ in range(rng.randint(0, 300))]
        y = [int(rng.random() < q) for q in p]
        groups = [rng.choice(("g1", "g2")) for _ in p]
        fit = impl.fit_label_sets(p, y, groups, 0.1)
        out += [fit, impl.label_set_coverage(p, y, groups, fit), [impl.predict_label_set(q, "g1", fit) for q in p]]
    return out


class _Mean:
    """A deterministic combiner: the running hit rate, blended with the mean voice."""

    def __init__(self) -> None:
        self.hits: list[bool] = []

    def predict_proba_one(self, x: Mapping[str, float]) -> dict[bool, float]:
        if not x:
            return {}
        rate = (sum(self.hits) + 1) / (len(self.hits) + 2)
        p = 0.5 * rate + 0.5 * sum(x.values()) / len(x)
        return {False: 1 - p, True: p}

    def learn_one(self, x: Mapping[str, float], y: bool) -> None:
        del x
        self.hits.append(y)


def _forecast(impl: Impl) -> object:
    rng = random.Random(606)
    out: list[object] = []
    for n in (0, 3, 50, 700):
        fct = [rng.random() for _ in range(n)]
        obs = [rng.random() < f * f for f in fct]
        ref = [rng.uniform(0.2, 0.8) for _ in range(n)]
        clusters = [i // 7 for i in range(n)]
        curve = impl.reliability(obs, fct, bins=8)
        out += [impl.score(obs, fct), curve, impl.ece(curve), impl.mce(curve), impl.decompose(curve)]
        out += [
            impl.brier_skill(obs, fct, ref),
            impl.brier_skill(obs, fct, ref, clusters, level=0.9, n_resamples=300, seed=5),
        ]
    t0 = datetime(2020, 1, 1, tzinfo=UTC)
    events = []
    for d in range(120):
        y = rng.random() < 0.5
        resolve = None if d % 11 == 0 else t0 + timedelta(days=d + rng.randint(0, 5))
        events.append(
            impl.Event(
                x={"a": rng.random(), "b": 0.8 if y else 0.3},
                forecast_time=t0 + timedelta(days=d),
                resolve_time=resolve,
                resolution=None if resolve is None else y,
            )
        )
    out += [impl.walk_forward(_Mean(), events), impl.holdout_start(events, 0.25)]
    out.append(impl.compare({"m1": _Mean(), "m2": _Mean()}, events, since=t0 + timedelta(days=60)))
    return out


def _multitest(impl: Impl) -> object:
    rng = random.Random(707)
    out: list[object] = []
    for m in (0, 1, 2, 5, 20, 60):
        for grid in (False, True):
            ps: list[float | None] = [(rng.randint(1, 200) / 201.0) if grid else rng.random() ** 3 for _ in range(m)]
            ps = [None if rng.random() < 0.1 else p for p in ps]
            out += [impl.bh_fdr(ps), impl.bh_fdr(ps, 0.05, dependent=False)]
    for _ in range(30):
        pairs = [(rng.choice(("yes", "no")), rng.choice(("yes", "no", "yes"))) for _ in range(rng.randint(0, 40))]
        out += [impl.cohen_kappa(pairs), impl.kappa_ci(pairs), impl.gwet_ac1(pairs)]
    return out


FAMILIES: dict[str, Callable[[Impl], object]] = {
    "basic": _basic,
    "sharpe": _sharpe,
    "purged_cv": _purged_cv,
    "pbo": _pbo,
    "conformal": _conformal,
    "forecast": _forecast,
    "multitest": _multitest,
}


def namespace(*modules: object) -> SimpleNamespace:
    """The public names of `modules`, merged (a later module wins a shared name)."""
    merged: dict[str, object] = {}
    for m in modules:
        merged.update({k: v for k, v in vars(m).items() if not k.startswith("_")})
    return SimpleNamespace(**merged)


def current() -> dict[str, Impl]:
    """This package's implementations, under the names the families call."""
    return {
        "basic": basic,
        "sharpe": sharpe,
        "purged_cv": purged_cv,
        "pbo": pbo,
        "conformal": conformal,
        "forecast": namespace(score, skill, walk),
        "multitest": namespace(multitest, agreement),
    }


#: The outputs of the move-time run (see the module docstring).
FROZEN: dict[str, object] = json.loads((Path(__file__).parent / "parity_frozen.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_outputs_match_the_move_time_run(family: str) -> None:
    got = json.loads(json.dumps(canon(FAMILIES[family](current()[family]))))
    assert close(got, FROZEN[family]) == []


def test_canon_rounds_and_orders() -> None:
    assert canon({"b": 1.5, "a": (float("nan"), -0.0)}) == {"a": ["nan", 0.0], "b": 1.5}
    with pytest.raises(TypeError):
        canon(object())


def test_close_names_every_departure() -> None:
    want = {"a": [1.0, 2, True, "x"], "b": {"c": 0.5}}
    assert close({"a": [1.0 + 1e-12, 2, True, "x"], "b": {"c": 0.5}}, want) == []
    off = close({"a": [1.1, 3, 1, "x"], "b": {"c": 0.5}}, want)
    assert off == ["/a[0]: 1.1 != 1.0", "/a[1]: 3 != 2", "/a[2]: 1 != True"]
    assert close({"a": [1.0], "b": {}}, want) == ["/a: length 1 != 4", "/b: keys [] != ['c']"]
    assert close(True, 1.0) == [": True != 1.0"]
