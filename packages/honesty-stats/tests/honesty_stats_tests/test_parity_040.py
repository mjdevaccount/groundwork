"""Numerical parity of the 0.4.0 `baseline` module with the implementations it replaced, frozen as a fixture.

The protocol of `test_parity.py` (its `canon` and `close`, the same tolerance). At the move each
family below ran against BOTH the earlier implementations, adapted to these signatures (the earlier
placebo function built its per-item counts itself; the adapter handed it these rows' counts), and
this package: every structure, count and None agreed exactly and every number bit for bit (the same
numpy and scipy operations in the same order). This package's outputs of that run are frozen in
`parity_040_frozen.json`.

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

from honesty_stats import baseline
from honesty_stats_tests.test_parity import canon, close

if TYPE_CHECKING:
    from collections.abc import Callable

Impl = Any

SIDES = ("a", "b", "c")

Cell = tuple[str, str, str, str, int]
Row = tuple[str, str, int, int, int, int]


def _cells(rng: random.Random, n_clusters: int, n_strata: int, skill: float, lean: float) -> list[Cell]:
    """Labelled items: the label matches the outcome with probability `skill`, else is drawn with a lean."""
    cells: list[Cell] = []
    for k in range(n_clusters):
        drift = rng.random()
        for s in range(n_strata):
            for _ in range(rng.randint(1, 6)):
                outcome = "a" if rng.random() < drift else rng.choice(SIDES[1:])
                label = outcome if rng.random() < skill else ("a" if rng.random() < lean else rng.choice(SIDES))
                cells.append((f"k{k:03d}", f"s{s}", label, outcome, rng.randint(0, 4)))
    return cells


def _independence(impl: Impl) -> object:
    rng = random.Random(401)
    out: list[object] = []
    for n_clusters, n_strata, skill, lean in (
        (40, 2, 0.2, 0.5),
        (40, 2, 0.0, 0.9),
        (12, 3, 0.5, 0.3),
        (4, 1, 0.3, 0.5),
        (5, 1, 0.0, 0.5),
        (90, 2, 0.05, 0.6),
    ):
        cells = _cells(rng, n_clusters, n_strata, skill, lean)
        out.append(impl.independence_excess(cells, n_resamples=400, seed=n_clusters))
    cells = _cells(rng, 30, 2, 0.1, 0.5)
    out.append(impl.independence_excess(cells))
    out.append(impl.independence_excess(cells, level=0.9, n_resamples=300, seed=7))
    out.append(impl.independence_excess([]))
    out.append(impl.independence_excess([("k1", "s", "a", "a", 0)]))
    out.append(impl.independence_excess([(f"k{i}", "s", "a", "a", 2) for i in range(8)], n_resamples=200))
    out.append(
        impl.independence_excess([(f"k{i}", "s", "a", "b" if i % 2 else "a", 1) for i in range(9)], n_resamples=200)
    )
    return out


def _rows(
    rng: random.Random,
    shape: tuple[int, int],
    hit_p: float,
    base_p: float,
    no_placebo: frozenset[int] = frozenset(),
) -> list[Row]:
    """`shape` = (clusters, strata) of items with real and placebo trials; strata in `no_placebo` get none."""
    n_clusters, n_strata = shape
    rows: list[Row] = []
    for k in range(n_clusters):
        for s in range(n_strata):
            for _ in range(rng.randint(1, 4)):
                t = int(rng.random() < 0.7)
                h = int(t and rng.random() < hit_p)
                pt = 0 if s in no_placebo else rng.randint(0, 40)
                ph = sum(rng.random() < base_p for _ in range(pt))
                rows.append((f"k{k:03d}", f"s{s}", h, t, ph, pt))
    return rows


def _placebo(impl: Impl) -> object:
    rng = random.Random(402)
    out: list[object] = []
    for n_clusters, n_strata, hit_p, base_p in (
        (40, 2, 0.7, 0.6),
        (40, 1, 0.5, 0.5),
        (12, 3, 0.4, 0.55),
        (4, 2, 0.6, 0.5),
        (5, 1, 0.8, 0.3),
        (80, 2, 0.62, 0.61),
    ):
        out.append(
            impl.placebo_excess(_rows(rng, (n_clusters, n_strata), hit_p, base_p), n_resamples=400, seed=n_clusters)
        )
    rows = _rows(rng, (30, 3), 0.6, 0.5, no_placebo=frozenset({1}))
    out.append(impl.placebo_excess(rows))
    out.append(impl.placebo_excess(rows, level=0.9, n_resamples=300, seed=7))
    out.append(impl.placebo_excess(_rows(rng, (20, 2), 0.6, 0.5, no_placebo=frozenset({0, 1})), n_resamples=200))
    out.append(impl.placebo_excess([]))
    out.append(impl.placebo_excess([("k1", "s", 0, 0, 3, 9), ("k2", "s", 0, 0, 1, 4)]))
    out.append(impl.placebo_excess([(f"k{i}", "s", 1, 1, 5, 10) for i in range(7)], n_resamples=200))
    return out


FAMILIES: dict[str, Callable[[Impl], object]] = {"independence": _independence, "placebo": _placebo}


def current() -> Impl:
    """This package's implementations, under the names the families call."""
    return SimpleNamespace(independence_excess=baseline.independence_excess, placebo_excess=baseline.placebo_excess)


#: The outputs of the move-time run (see the module docstring).
FROZEN_PATH = Path(__file__).parent / "parity_040_frozen.json"


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_outputs_match_the_move_time_run(family: str) -> None:
    frozen: dict[str, object] = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))
    got = json.loads(json.dumps(canon(FAMILIES[family](current()))))
    assert close(got, frozen[family]) == []
