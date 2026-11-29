"""Numerical parity of the 0.3.0 additions with the implementations they replaced, frozen as a fixture.

`parity_030_frozen.json` holds what the earlier implementations returned on the seeded inputs of
`_cases_030` (their dict shapes, their 6-place rounding of the hazard curve). This package must
return the same numbers, except where it departs on purpose (the CHANGELOG 0.3.0 list): no spells
fit nothing (None) instead of a flat curve at a rate of 0. The concordance cases hold distinct
durations, where every pair convention agrees; tied times are `test_hazard.py`'s.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from learn_kit import hazard, shrinkage
from learn_kit_tests import _cases_030 as cases

FROZEN: dict[str, Any] = json.loads((Path(__file__).parent / "parity_030_frozen.json").read_text(encoding="utf-8"))
REL = 1e-9


def spells(rows: list[dict[str, Any]]) -> list[hazard.Spell]:
    return [hazard.Spell(r["duration"], r["event"], r["group"]) for r in rows]


def as_legacy(fit: hazard.HazardFit) -> dict[str, Any]:
    """The earlier dict shape: 6-place rounding, `hazard` for a curve, `states` for the groups."""
    return {
        "method": "hazard" if fit.method == "curve" else "flat",
        "n_buckets": fit.n_buckets,
        "t_max": round(fit.t_max, 6),
        "bucket_width": round(fit.bucket_width, 6),
        "n": fit.n,
        "n_events": fit.n_events,
        "censored_frac": round(fit.censored_frac, 4),
        "pooled_hazard": round(fit.pooled, 6),
        "buckets": [round(h, 6) for h in fit.hazards],
        "states": {
            g: {"buckets": [round(h, 6) for h in c.hazards], "n": c.n, "n_events": c.n_events}
            for g, c in fit.groups.items()
        },
    }


def from_legacy(params: dict[str, Any]) -> hazard.HazardFit:
    groups = {g: hazard.GroupCurve(tuple(c["buckets"]), c["n"], c["n_events"]) for g, c in params["states"].items()}
    return hazard.HazardFit(
        "curve" if params["method"] == "hazard" else "flat",
        params["n_buckets"],
        params["t_max"],
        params["bucket_width"],
        params["n"],
        params["n_events"],
        params["censored_frac"],
        params["pooled_hazard"],
        tuple(params["buckets"]),
        groups,
    )


def test_the_fixture_covers_every_family() -> None:
    assert len(FROZEN["hazard"]) == len(cases.hazard_cases())
    assert len(FROZEN["concordance"]) == len(cases.concordance_cases())
    assert len(FROZEN["shrink"]) == len(cases.shrink_cases())
    methods = {p["method"] for p in FROZEN["hazard"]}
    assert methods == {"hazard", "flat"}
    assert any(p["states"] for p in FROZEN["hazard"])


@pytest.mark.parametrize("i", range(len(cases.hazard_cases())))
def test_the_hazard_fit_matches_the_frozen_curve(i: int) -> None:
    rows, nb, t_max = cases.hazard_cases()[i]
    want = FROZEN["hazard"][i]
    got = hazard.fit(spells(rows), nb, t_max=t_max)
    if not rows:  # the departure: no spells is no fit, never a curve at a rate of 0
        assert got is None
        assert want["n"] == 0
        assert want["pooled_hazard"] == 0.0
        return
    assert got is not None
    assert as_legacy(got) == want


@pytest.mark.parametrize("i", range(len(cases.concordance_cases())))
def test_concordance_matches_the_frozen_c(i: int) -> None:
    pytest.importorskip("sksurv")
    from learn_kit.adapters import sksurv

    _fit_rows, held, _nb = cases.concordance_cases()[i]
    want = FROZEN["concordance"][i]
    got = sksurv.concordance(from_legacy(want["params"]), spells(held))
    if want["c"] is None:
        assert got is None
    else:
        assert got is not None
        assert math.isclose(got, want["c"], rel_tol=1e-12)


def _close(got: float | None, want: float | None) -> bool:
    if got is None or want is None:
        return got is None and want is None
    return math.isclose(got, want, rel_tol=REL, abs_tol=1e-15)


@pytest.mark.parametrize("i", range(len(cases.shrink_cases())))
def test_shrinkage_matches_the_frozen_cells(i: int) -> None:
    rows = cases.shrink_cases()[i]
    want = FROZEN["shrink"][i]
    cells = [shrinkage.Cell(r["stratum"], r["group"], r["n"], r["k"], r["s1"], r["s2"]) for r in rows]
    model = shrinkage.HierarchicalShrinkage().fit(cells)
    index = {f"{r['stratum']}|{r['unit']}": j for j, r in enumerate(rows)}
    for pos, key in enumerate(want["order"]):
        j = index[key]
        assert _close(model.rate_[j], want["rate"][pos]), key
        assert _close(model.mean_[j], want["mean"][pos]), key
    for s, w in want["strata"].items():
        prior = model.strata_[s]
        assert (prior.pool.n, prior.pool.k) == (w["n"], w["k"])
        assert _close(prior.pool.rate, w["rate"])
        assert _close(prior.pool.mean, w["mean"])
        assert _close(prior.strength, w["strength"])
        assert _close(prior.pseudo, w["pseudo"])
    for key, w in want["groups"].items():
        s, g = key.split("|")
        pool = model.groups_[(s, g)]
        assert _close(pool.rate, w["rate"]), key
        assert _close(pool.mean, w["mean"]), key
