"""forecast.walk: a combiner replayed in time order never hears an outcome before it was known."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from honesty_stats.forecast import Combiner, Event, compare, holdout_start, walk_forward

if TYPE_CHECKING:
    from collections.abc import Mapping

T0 = datetime(2026, 1, 1, tzinfo=UTC)


class Recorder:
    """A combiner that answers (outcomes heard) / 10."""

    def __init__(self) -> None:
        self.heard: list[bool] = []

    def predict_proba_one(self, x: Mapping[str, float]) -> dict[bool, float]:
        del x
        p = len(self.heard) / 10
        return {False: 1 - p, True: p}

    def learn_one(self, x: Mapping[str, float], y: bool) -> None:
        del x
        self.heard.append(y)


class Voice:
    """A combiner that repeats one voice, and abstains without it (or with an invalid one)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def predict_proba_one(self, x: Mapping[str, float]) -> dict[bool, float]:
        if self.name not in x:
            return {}
        p = x[self.name]
        return {False: 1 - p, True: p}

    def learn_one(self, x: Mapping[str, float], y: bool) -> None:
        del x, y


def ev(day: int, resolve_day: int | None, y: bool | None, **x: float) -> Event:
    return Event(
        x=x,
        forecast_time=T0 + timedelta(days=day),
        resolve_time=None if resolve_day is None else T0 + timedelta(days=resolve_day),
        resolution=y,
    )


def test_the_protocol_is_structural() -> None:
    combiners: list[Combiner] = [Recorder(), Voice("a")]
    assert len(combiners) == 2


def test_an_outcome_is_heard_only_once_known() -> None:
    events = [ev(3, 4, True, a=0.5), ev(0, 3, False, a=0.5), ev(1, 9, True, a=0.5), ev(5, None, None, a=0.5)]
    rec = Recorder()
    got = walk_forward(rec, events)
    # day 0 and day 1 hear nothing; day 3 hears day 0's outcome (it resolves AT day 3);
    # day 5 hears day 0 and day 3; day 1 resolves on day 9 and is never heard.
    assert got == [pytest.approx(0.1), pytest.approx(0.0), pytest.approx(0.0), pytest.approx(0.2)]
    assert rec.heard == [False, True]


def test_an_abstention_or_an_invalid_probability_is_none_and_the_order_is_the_inputs() -> None:
    got = walk_forward(Voice("a"), [ev(1, 2, True, a=0.8), ev(0, 1, True, b=0.6), ev(2, 3, True, a=1.5)])
    assert got == [pytest.approx(0.8), None, None]
    assert walk_forward(Voice("a"), []) == []
    assert not ev(0, None, True).resolved and not ev(0, 1, None).resolved and ev(0, 1, False).resolved


def test_holdout_start_splits_the_resolved_events() -> None:
    events = [ev(d, d + 1, True, a=0.5) for d in range(10)] + [ev(20, None, None, a=0.5)]
    assert holdout_start(events, 0.2) == T0 + timedelta(days=8)
    assert holdout_start(events[:1], 0.2) is None
    assert holdout_start(events, 1.0) is None


def test_compare_scores_every_combiner_on_the_same_events() -> None:
    rng = random.Random(3)
    events = []
    for d in range(400):
        y = rng.random() < 0.5
        x = {"sharp": 0.8 if y else 0.2, "noise": rng.random()}
        if d % 9 == 0:
            del x["sharp"]  # the sharp voice is silent here, so this event is left out for everyone
        events.append(ev(d, d + 1, y, **x))
    got = compare({"sharp": Voice("sharp"), "noise": Voice("noise")}, events, since=T0 + timedelta(days=200))
    assert len({s.n for s in got.values()}) == 1
    sharp, noise = got["sharp"].brier_score, got["noise"].brier_score
    assert sharp is not None and noise is not None and sharp < noise
    assert {s.n for s in compare({"noise": Voice("noise")}, events).values()} == {400}
