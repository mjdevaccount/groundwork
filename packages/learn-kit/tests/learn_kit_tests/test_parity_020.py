"""Numerical parity of the 0.2.0 additions with the implementations they replaced, frozen as a fixture.

At the move, this package ran through thin wrappers that rebuild the earlier implementations' shapes
(their dicts, their 4-place rounding, their vocabulary) against those earlier implementations on
about 60,000 seeded cases, every branch of the health ladder and of retirement reached: every
decision, rule, count, digest and rounded number agreed exactly, except where this package departs
on purpose (the CHANGELOG 0.2.0 list: non-finite metrics, thresholds, weights and sample sizes read
as unknown; `lifecycle.health` compares unrounded; inconsistent records are `could_not_run`; the
retirement reasons are generic and sets normalise sorted). The families below pin this
package's own outputs on fixed inputs, frozen in `parity_020_frozen.json`, so a later change cannot
drift silently; regenerate only for a deliberate change (`python -m learn_kit_tests.test_parity_020`).
"""

from __future__ import annotations

import dataclasses
import json
import math
import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

from learn_kit import gate, identity, lifecycle, weights

if TYPE_CHECKING:
    from collections.abc import Callable

FROZEN_PATH = Path(__file__).parent / "parity_020_frozen.json"
REL = 1e-8


def canon(obj: object) -> Any:
    """JSON-able form: dataclasses as dicts, tuples as lists, non-finite floats as strings."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: canon(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): canon(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [canon(v) for v in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    return obj


def close(got: Any, want: Any, path: str = "") -> list[str]:
    """Every place `got` and `want` differ, floats at relative 1e-8."""
    if isinstance(want, dict) and isinstance(got, dict):
        if got.keys() != want.keys():
            return [f"{path}: keys {sorted(got)} != {sorted(want)}"]
        return [d for k in want for d in close(got[k], want[k], f"{path}.{k}")]
    if isinstance(want, list) and isinstance(got, list):
        if len(got) != len(want):
            return [f"{path}: len {len(got)} != {len(want)}"]
        return [d for i, (g, w) in enumerate(zip(got, want, strict=True)) for d in close(g, w, f"{path}[{i}]")]
    if isinstance(want, float) and isinstance(got, float | int) and not isinstance(got, bool):
        return [] if math.isclose(got, want, rel_tol=REL, abs_tol=1e-12) else [f"{path}: {got} != {want}"]
    return [] if got == want and type(got) is type(want) else [f"{path}: {got!r} != {want!r}"]


def _gate() -> object:
    rng = random.Random(201)
    out: list[object] = []
    for _ in range(40):
        unknown = [None, math.nan] if rng.random() < 0.5 else []
        vals = [rng.choice([*unknown, rng.uniform(0.9, 2), rng.uniform(-1, 2)]) for _ in range(5)]
        clauses = [
            gate.at_least("a", vals[0], 0.95),
            gate.below("b", vals[1], 0.2),
            gate.at_least("c", vals[2], vals[3]),
            gate.above("d", vals[4], 0.0),
            gate.check("e", rng.random() < 0.9),
        ]
        out.append(gate.decide("g", clauses).as_dict())
    return out


def _weights() -> object:
    rng = random.Random(202)
    out: list[object] = []
    for _ in range(40):
        value = rng.choice([None, rng.uniform(-0.5, 0.5)])
        n = rng.choice([0.0, 12.5, 80.0, 400.0])
        out.append(weights.shrink(value, n, 50.0))
        out.append(
            weights.earn(value, n, trusted=rng.random() < 0.6, prior=rng.uniform(-2, 2), alpha=0.3, w_max=2.0, k0=50.0)
        )
    named = {f"s{i}": (rng.uniform(0, 2), rng.choice((-1, 1))) for i in range(12)}
    out.append(weights.tilt(named, {k: rng.uniform(-1, 1) for k in named}))
    return out


def _lifecycle() -> object:
    rng = random.Random(203)
    bounds = {"dd_floor": 1.0, "tuw_mult": 3.0, "tuw_min": 0.5, "tuw_max": 0.9, "tuw_default": 0.75}
    out: list[object] = []
    for _ in range(30):
        dd, tuw = lifecycle.envelope(rng.choice([None, rng.uniform(0, 6)]), rng.uniform(0, 0.4), **bounds)
        rules = lifecycle.DeathRules(5.0, 0.5, 0.5, 20, dd, tuw, 1.5)
        xs = [rng.gauss(rng.uniform(-1.5, 0.5), 1.0) for _ in range(rng.choice([0, 3, 25, 60]))]
        out.append([dd, tuw, lifecycle.health(xs, rules, expected=0.1, sigma=rng.choice([None, 1.0]))])
    plain = lifecycle.DeathRules(5.0, 0.5, 0.5, 20, 1.0, 0.75, 1.5)
    out.append(lifecycle.health([0.1, math.nan], plain, expected=0.0, sigma=1.0))
    sprt: dict[str, Any] = {"floor": -6.0, "p1": 0.6, "alpha": 0.1, "beta": 0.1, "min_n": 8, "truncate_at": 40}
    for _ in range(30):
        paired = rng.randint(0, 60)
        won = rng.randint(0, paired + 2)
        out.append(lifecycle.retire(paired, won, rng.choice([None, rng.uniform(-0.8, 0.3), math.nan]), **sprt))
    pool = ["c_0", "c_1", "c_2", "c_3", 5, None]
    for _ in range(10):
        ranking = [rng.choice(pool) for _ in range(4)]
        out.append(lifecycle.pick_challengers(rng.choice(pool), ranking, cap_free=3, eligible=lambda k: k != "c_0"))
    return out


def _identity() -> object:
    rng = random.Random(204)
    words = ["Two-sample t", "  rank  IC ", "", None, ["a", "B "], ("x", None), 200]
    fields = ("analysis", "conditions", "exclusions")
    return [identity.fingerprint({f: rng.choice(words) for f in fields}, required=("analysis",)) for _ in range(20)]


FAMILIES: dict[str, Callable[[], object]] = {
    "gate": _gate,
    "weights": _weights,
    "lifecycle": _lifecycle,
    "identity": _identity,
}


def test_outputs_match_the_move_time_run() -> None:
    frozen: dict[str, object] = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))
    assert sorted(frozen) == sorted(FAMILIES)
    for family, fn in FAMILIES.items():
        assert close(json.loads(json.dumps(canon(fn()))), frozen[family], family) == []


def test_close_can_fail() -> None:
    assert close({"a": [1.0, "x"]}, {"a": [1.0 + 1e-6, "x"]}) != []
    assert close([1, 2], [1]) != []
    assert close({"a": 1}, {"b": 1}) != []
    assert close(True, 1) != []


if __name__ == "__main__":  # pragma: no cover - the regeneration path, run by hand for a deliberate change
    FROZEN_PATH.write_text(
        "{\n" + ",\n".join(f"{json.dumps(f)}: {json.dumps(canon(fn()))}" for f, fn in FAMILIES.items()) + "\n}\n",
        encoding="utf-8",
    )
