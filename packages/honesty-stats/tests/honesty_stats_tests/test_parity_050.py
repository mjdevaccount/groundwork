"""Numerical parity of the 0.5.0 `investing`, `verdict` and `rank.sign_rank_agreement` with the code they replaced.

`test_parity.py`'s protocol (`canon`, `close`) and `test_parity_030.py`'s regeneration rule. At the
move each family ran against BOTH the earlier implementations, adapted to these signatures (the
earlier ledger took its three levels as defaults, the earlier verdicts read them out of a result
dict, and the earlier agreement rounded its outputs and called `scipy.stats.spearmanr`, so both
sides were compared at its rounding; the spent note is a parameter now, so it was compared as
present or absent), and these modules: every structure, count and None agreed exactly and every
number bit for bit. Their outputs of that run are frozen in
`parity_050_frozen.json`.
"""

from __future__ import annotations

import itertools
import json
import random
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from honesty_stats.investing import AlphaInvesting
from honesty_stats.rank import sign_rank_agreement
from honesty_stats.verdict import evidence_tier, family_verdict
from honesty_stats_tests.test_parity import canon, close

if TYPE_CHECKING:
    from collections.abc import Callable

FROZEN_PATH = Path(__file__).parent / "parity_050_frozen.json"


def _investing() -> object:
    """Ledgers over seeded histories of looks and gated rejections, at two parameter sets."""
    rng = random.Random(501)
    out: list[object] = []
    for alpha, spend, floor in ((0.10, 0.5, 1e-4), (0.05, 0.25, 1e-3)):
        for _ in range(12):
            ledger = AlphaInvesting(alpha=alpha, spend_frac=spend, floor=floor)
            trace: list[object] = [ledger.state()]
            for _ in range(rng.randint(1, 30)):
                trace.append(ledger.invest(reject=rng.random() < 0.15, n_looks=rng.randint(0, 9)))
                trace.append(ledger.next_alpha())
            out.append(trace)
    return out


def _tiers() -> object:
    return [
        evidence_tier(sufficient=s, gated=g, promoted=p, lower_bound_positive=lb)
        for s, g, p, lb in itertools.product((False, True), repeat=4)
    ]


def _family() -> object:
    values = (None, -0.3, -0.0001, 0.0, 0.0001, 0.2)
    return [
        family_verdict(promoted=p, winner_mean=m, winner_upper=u)
        for p, m, u in itertools.product((False, True), values, values)
    ]


def _agreement() -> object:
    rng = random.Random(502)
    out: list[object] = []
    for n in (0, 1, 2, 3, 4, 7, 15, 40):
        for _ in range(6):
            xs = [None if rng.random() < 0.2 else round(rng.gauss(0, 1), rng.choice((1, 4))) for _ in range(n)]
            ys = [None if rng.random() < 0.2 else round(rng.gauss(0, 1), rng.choice((1, 4))) for _ in range(n)]
            out.append(sign_rank_agreement(xs, ys))
    out.append(sign_rank_agreement([1.0, 2.0, 3.0], [5.0, 5.0, 5.0]))  # constant: spearman None
    return out


FAMILIES: dict[str, Callable[[], object]] = {
    "investing": _investing,
    "tiers": _tiers,
    "family": _family,
    "agreement": _agreement,
}


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_matches_the_move_time_run(family: str) -> None:
    want = json.loads(FROZEN_PATH.read_text(encoding="utf-8"))[family]
    assert close(json.loads(json.dumps(canon(FAMILIES[family]()))), want) == []
