"""The per-step ETA model, its tracker and the verdict on it."""

from __future__ import annotations

from typing import Any

import pytest

from platform_kit.jobs.queue import Hooks
from platform_kit.jobs.queue.eta import (
    EtaModel,
    EtaTracker,
    RunState,
    StepStats,
    build_model,
    eta_seconds,
    judge,
    realized_error,
    remaining_ms,
    step_key,
)
from platform_kit.watch.spec import Status

from .rig import Log, Rec


@pytest.mark.parametrize(
    ("label", "key"),
    [
        ("anchors: anchor mining 2026-10-02 (XYZ)", "anchors"),
        ("enrich (1100/4275)", "enrich"),
        ("chunk 9 (63 sess)", "chunk"),
        ("slice+replay 2026-07-06 (X)", "slice+replay"),
        ("fold 3/6", "fold"),
        ("loaded 53374 moments", "loaded moments"),
        ("123", "123"),
        (": rest", ": rest"),
        ("", ""),
    ],
)
def test_step_key_keeps_the_stable_name(label: str, key: str) -> None:
    assert step_key(label) == key


def _runs(n: int, **phases: float | None) -> list[dict[str, float | None]]:
    return [dict(phases) for _ in range(n)]


def test_build_model_needs_enough_runs_and_skips_empty_ones() -> None:
    assert build_model(_runs(4, a=1.0)) is None
    m = build_model([*_runs(5, **{"a 1": 100.0, "a 2": 300.0, "b": 50.0, "c": None}), {}])
    assert m is not None and m.n_runs == 5
    assert m.steps["a"] == StepStats(per_occ_ms=200.0, per_run_ms=400.0, runs=5)
    assert "c" not in m.steps
    assert build_model(_runs(2, a=1.0), min_runs=2) is not None


def _state(**kw: Any) -> RunState:
    base: dict[str, Any] = {"banked": {}, "current_label": "a", "current_elapsed_ms": 0.0, "step": 0,
                            "total": None, "key_first_step": 0, "key_occurrences": 1}  # fmt: skip
    return RunState(**{**base, **kw})


MODEL = EtaModel(
    n_runs=4,
    steps={
        "a": StepStats(per_occ_ms=100.0, per_run_ms=1000.0, runs=4),
        "b": StepStats(per_occ_ms=500.0, per_run_ms=500.0, runs=2),
        "rare": StepStats(per_occ_ms=9.0, per_run_ms=9.0, runs=1),
    },
)


def test_remaining_ms_by_whole_step_counter_and_unknowns() -> None:
    assert remaining_ms(MODEL, _state(current_label="never seen")) is None
    # not counter-driven: the step's whole-run median minus what it spent; b is ahead, rare is not
    assert remaining_ms(MODEL, _state(current_elapsed_ms=200.0)) == 800.0 + 500.0
    # counter-driven: the 2nd occurrence began 10 units in -> 10 units each; 40 left = 4 x 100ms
    st = _state(current_label="a 2", step=10, total=50, key_first_step=0, key_occurrences=2, current_elapsed_ms=50.0)
    assert remaining_ms(MODEL, st) == 4 * 100.0 - 50.0 + 500.0
    # b already banked this run, so it is behind us
    assert remaining_ms(MODEL, _state(banked={"b": 400}, current_elapsed_ms=100.0)) == 900.0
    # outran its history: unknown, not "almost done"
    assert remaining_ms(MODEL, _state(current_elapsed_ms=5000.0)) is None


def test_eta_seconds_rounds_up_and_is_none_without_a_model() -> None:
    assert eta_seconds(None, _state()) is None
    assert eta_seconds(MODEL, _state(current_elapsed_ms=999_999.0)) is None
    assert eta_seconds(MODEL, _state(banked={"b": 1}, current_elapsed_ms=999.5)) == 1


def test_realized_error_skips_the_last_second() -> None:
    assert realized_error([(9.5, 3)], 10.0) is None
    assert realized_error([(0.0, 10), (5.0, 10), (9.9, 0)], 10.0) == {"n": 2, "median_abs_pct": 50.0}


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


async def test_tracker_primes_observes_and_judges_a_success() -> None:
    tel_log, unit = Log(), Rec()

    async def history(kind: str) -> list[dict[str, float | None]]:
        assert kind == "k"
        return _runs(5, **{"a 1": 1000.0, "a 2": 1000.0, "b": 2000.0})

    clock = _Clock()
    t = EtaTracker(history, hooks=Hooks(log=tel_log, current_unit=lambda: unit), clock=clock, max_samples=2)
    assert await t.prime(0, "k") is False  # an untracked job
    assert t.observe(1, step=0, total=None, state=("a 1", 100.0, {})) is None  # not primed
    assert await t.prime(1, "k") is True
    assert t.observe(1, step=0, total=None, state=None) is None
    assert t.observe(1, step=0, total=None, state=(None, 100.0, {})) is None
    first = t.observe(1, step=0, total=4, state=("a 1", 100.0, {}))
    assert first == 4  # a: 2000 per run + b: 2000 ahead
    clock.t = 101.0
    assert t.observe(1, step=0, total=4, state=("a 1", 100.0, {})) == 3  # same label: no new sample
    clock.t = 102.0
    second = t.observe(1, step=2, total=4, state=("a 2", 102.0, {"a 1": 2000}))
    assert second is not None  # same key, a new occurrence: counter-driven now
    clock.t = 103.0
    t.observe(1, step=3, total=4, state=("b", 103.0, {"a 1": 2000, "a 2": 1000}))  # sample cap reached
    clock.t = 106.0
    t.note_success(1)
    assert unit.notes["eta_err"]["published"] == 2
    assert t.settle(1, succeeded=True) is None  # already settled


async def test_tracker_fails_open_and_never_judges_a_failure() -> None:
    log, degraded = Log(), list[str]()

    async def broken(kind: str) -> list[dict[str, float | None]]:
        raise RuntimeError("read failed")

    t = EtaTracker(broken, hooks=Hooks(log=log, degraded=degraded.append))
    assert await t.prime(1, "k") is False
    assert log.events() == ["job_eta_prime_failed"] and degraded

    few = EtaTracker()  # the default history is empty: never enough runs
    assert await few.prime(1, "k") is False
    few.note_success(1)  # nothing published: silent

    async def five(kind: str) -> list[dict[str, float | None]]:
        return _runs(5, a=1000.0)

    clock = _Clock()
    t2 = EtaTracker(five, clock=clock)
    await t2.prime(2, "k")
    t2.observe(2, step=0, total=None, state=("a", 100.0, {}))
    assert t2.settle(2, succeeded=False) is None
    await t2.prime(3, "k")
    t2.observe(3, step=0, total=None, state=("a", 100.0, {}))
    clock.t = 100.5  # finished inside the last second: nothing judgeable
    assert t2.settle(3, succeeded=True) is None
    await t2.prime(4, "k")
    t2.observe(4, step=0, total=None, state=("a", 100.0, {}))
    clock.t = 102.0
    t2.note_success(4)  # no current unit: judged, noted nowhere


def test_judge_ranks_insufficient_down_ok() -> None:
    assert judge({"runs": 3, "median_abs_pct": 90.0}).status is Status.INSUFFICIENT
    assert judge({"runs": 9, "median_abs_pct": None}).status is Status.INSUFFICIENT
    assert judge({}).status is Status.INSUFFICIENT
    down = judge({"runs": 9, "median_abs_pct": 80.0}, advice="look here")
    assert down.status is Status.DOWN and down.detail.endswith("look here")
    ok = judge({"runs": 9, "median_abs_pct": 20.0}, window_days=7)
    assert ok.status is Status.OK and ok.metrics == {"runs": 9, "median_abs_pct": 20.0, "window_days": 7}
