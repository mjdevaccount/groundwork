"""latest() and failing(): which runs count as a schedule's, and when a schedule is failing.

The must-fire cases: two failures with skips between them are sustained, not a blip; a schedule
with one failed run fails. The must-not-fire cases: a success in either of the two latest runs, and
a latest run the caller's predicate calls a managed skip. Then the judge over `FakeEngine`, the
way a consumer wires it: runs from `Engine.runs`, the predicate reading `Engine.result`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from platform_kit.jobs import EngineBlind, Run, RunState
from platform_kit.jobs.judge import Failing, failing, latest
from platform_kit.testing.jobs import FakeEngine, World

T = datetime(2026, 1, 5, 15, 0, tzinfo=UTC)
A = "f/x/a"


def run(i: int, state: RunState = "failure", *, path: str | None = A, started: bool = True) -> Run:
    """Run `i` is `i` minutes before T, so a lower `i` is newer."""
    at = T - timedelta(minutes=i)
    return Run(id=str(i), state=state, created_at=at, schedule=path, started_at=at if started else None)


def never(_: Run) -> bool:
    return False


# -- latest ----------------------------------------------------------------------------------------
def test_skipped_beats_between_two_failures_do_not_hide_them() -> None:
    runs = [run(1, "skipped"), run(2), run(3, "skipped"), run(4, "skipped"), run(5), run(6, "success")]
    assert [r.id for r in latest(runs)[A]] == ["2", "5"]


def test_a_real_success_counts_and_paths_are_kept_apart() -> None:
    runs = [run(1), run(2, "success", path="f/x/b"), run(3, "success"), run(4)]
    out = latest(runs)
    assert [r.id for r in out[A]] == ["1", "3"]
    assert [r.id for r in out["f/x/b"]] == ["2"]


def test_a_schedule_that_only_skipped_has_no_runs() -> None:
    assert latest([run(1, "skipped")]) == {}


def test_a_run_no_schedule_fired_is_not_a_schedules_run() -> None:
    assert latest([run(1, path=None), run(2, path=None)]) == {}


def test_input_order_does_not_matter_and_paths_come_newest_first() -> None:
    runs = [run(9, path="f/x/old"), run(5), run(1, path="f/x/new"), run(3)]
    out = latest(runs)
    assert list(out) == ["f/x/new", A, "f/x/old"]
    assert [r.id for r in out[A]] == ["3", "5"]


def test_an_unstarted_run_is_placed_by_its_creation() -> None:
    assert [r.id for r in latest([run(5), run(2, started=False), run(7)])[A]] == ["2", "5"]


def test_n_is_the_depth_and_must_be_positive() -> None:
    assert [r.id for r in latest([run(1), run(2), run(3)], n=3)[A]] == ["1", "2", "3"]
    with pytest.raises(ValueError, match="at least 1"):
        latest([], n=0)


# -- failing ---------------------------------------------------------------------------------------
def test_two_failures_in_a_row_fail() -> None:
    assert failing([run(1), run(2), run(3, "success")], is_managed_skip=never) == [Failing(A, run(1))]


def test_a_single_run_that_failed_fails() -> None:
    assert failing([run(1)], is_managed_skip=never) == [Failing(A, run(1))]


def test_failures_with_skips_between_them_are_sustained() -> None:
    runs = [run(1, "skipped"), run(2), run(3, "skipped"), run(4)]
    assert failing(runs, is_managed_skip=never) == [Failing(A, run(2))]


@pytest.mark.parametrize("states", [("success", "failure"), ("failure", "success"), ("success",)])
def test_a_success_in_either_latest_run_does_not_fail(states: tuple[RunState, ...]) -> None:
    runs = [run(i + 1, s) for i, s in enumerate(states)]
    assert failing(runs, is_managed_skip=never) == []


def test_a_canceled_run_does_not_succeed() -> None:
    assert failing([run(1, "canceled"), run(2)], is_managed_skip=never) == [Failing(A, run(1, "canceled"))]


def test_a_managed_skip_does_not_fail_and_is_asked_once_per_failing_schedule() -> None:
    asked: list[str] = []

    def skip(r: Run) -> bool:
        asked.append(r.id)
        return r.schedule == "f/x/shed"

    runs = [run(1), run(2), run(3, path="f/x/shed"), run(4, path="f/x/shed"), run(5, "success", path="f/x/ok")]
    assert failing(runs, is_managed_skip=skip) == [Failing(A, run(1))]
    assert asked == ["1", "3"]  # never the healthy schedule, never a second run


def test_failing_schedules_come_newest_latest_run_first() -> None:
    runs = [run(8, path="f/x/old"), run(2), run(1, path="f/x/new")]
    assert [f.path for f in failing(runs, is_managed_skip=never)] == ["f/x/new", A, "f/x/old"]


def test_nothing_to_judge_is_nothing_failing() -> None:
    assert failing([], is_managed_skip=never) == []


# -- over the port ---------------------------------------------------------------------------------
def test_the_judge_over_a_fake_engine_with_a_result_reading_predicate() -> None:
    """A consumer's wiring: runs from `Engine.runs`, the predicate reads `Engine.result`, and a
    result that cannot be read is not a skip (the failure stands)."""

    def at(i: int, path: str) -> Run:
        when = T - timedelta(minutes=i)
        return Run(id=f"{path}#{i}", state="failure", created_at=when, schedule=path, started_at=when)

    world = World(
        runs=[at(1, "f/x/broken"), at(2, "f/x/broken"), at(1, "f/x/gated"), at(3, "f/x/unread")],
        results={"f/x/gated#1": {"proceed": False}},
    )
    eng = FakeEngine(world)

    def gate_stop(r: Run) -> bool:
        try:
            result = eng.result(r.id)
        except EngineBlind:
            return False
        return isinstance(result, dict) and result.get("proceed") is False

    got = failing(eng.runs(since=T - timedelta(hours=6)), is_managed_skip=gate_stop)
    assert [f.path for f in got] == ["f/x/broken", "f/x/unread"]
