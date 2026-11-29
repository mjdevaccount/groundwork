"""run_forever: the backoff sequence, the reset on success, the ceiling raising the last failure,
the shut-gate nap, and a closed gate NOT forgiving a failure streak."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

import pytest

from platform_kit.daemon.loop import run_forever

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, dict[str, Any]]] = []

    def info(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("info", event, kw))

    def warning(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("warning", event, kw))

    def error(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("error", event, kw))


class _Stop(BaseException):
    """Ends a run_forever under test (BaseException: the loop retries only Exception)."""


def _script(outcomes: list[Exception | None]) -> Callable[[], None]:
    """run_once replaying outcomes: an Exception raises, None succeeds, running out ends the test."""
    it = iter(outcomes)

    def run_once() -> None:
        try:
            o = next(it)
        except StopIteration:
            raise _Stop from None
        if o is not None:
            raise o

    return run_once


def _run(
    outcomes: list[Exception | None],
    *,
    gate: Callable[[], bool] = lambda: True,
    secs: Callable[[], float] = lambda: 600.0,
    **kw: Any,
) -> tuple[BaseException, _Log, list[float], list[int]]:
    log = _Log()
    slept: list[float] = []
    beats: list[int] = []
    with pytest.raises((_Stop, RuntimeError)) as ei:
        run_forever(
            _script(outcomes),
            gate=gate,
            secs_to_open=secs,
            log=log,
            beat=lambda: beats.append(1),
            sleep=slept.append,
            **kw,
        )
    return ei.value, log, slept, beats


def test_backoff_doubles_from_two_and_caps_at_sixty() -> None:
    _exc, log, slept, _b = _run([RuntimeError("x")] * 9)
    assert slept == [2, 4, 8, 16, 32, 60, 60, 60, 60]
    warns = [kw for _lvl, evt, kw in log.lines if evt == "run_error_backoff"]
    assert [w["backoff"] for w in warns] == [2, 4, 8, 16, 32, 60, 60, 60, 60]
    assert all(type(w["backoff"]) is int for w in warns)  # whole seconds log as ints
    assert [w["consecutive_failures"] for w in warns] == list(range(1, 10))
    assert warns[0]["err"] == "x"


def test_a_fractional_backoff_logs_as_a_float() -> None:
    _exc, log, slept, _b = _run([RuntimeError("x")], backoff=(0.5, 1.0))
    assert slept == [0.5]
    assert log.lines[0][2]["backoff"] == 0.5


def test_a_success_resets_the_backoff_and_the_streak() -> None:
    _exc, log, slept, _b = _run([RuntimeError("a"), RuntimeError("b"), None, RuntimeError("c")])
    assert slept == [2, 4, 2]
    warns = [kw["consecutive_failures"] for _l, e, kw in log.lines if e == "run_error_backoff"]
    assert warns == [1, 2, 1]


def test_the_tenth_straight_failure_logs_and_raises_the_failure_itself() -> None:
    boom = [RuntimeError(f"f{i}") for i in range(10)]
    exc, log, slept, _b = _run(list[Exception | None](boom))
    assert exc is boom[-1]
    assert len(slept) == 9  # no sleep after the ceiling
    assert log.lines[-2] == ("warning", "run_error_backoff", {"err": "f9", "backoff": 60, "consecutive_failures": 10})
    assert log.lines[-1] == ("error", "run_failure_ceiling_exceeded", {"consecutive_failures": 10})


def test_event_names_and_ceiling_are_the_callers() -> None:
    exc, log, _s, _b = _run(
        [RuntimeError("p")] * 3, max_failures=3, error_event="poll_backoff", ceiling_event="poll_ceiling"
    )
    assert isinstance(exc, RuntimeError)
    assert [e for _l, e, _k in log.lines] == ["poll_backoff"] * 3 + ["poll_ceiling"]


def test_a_shut_gate_naps_and_beats_without_running() -> None:
    gate = iter([False, False, True])
    secs = iter([3.0, 900.0])
    _exc, log, slept, beats = _run(
        [], gate=lambda: next(gate), secs=lambda: next(secs), closed_event="window_closed_sleeping"
    )
    assert slept == [5, 60]  # max(5, min(secs, 60))
    assert [kw["seconds"] for _l, e, kw in log.lines if e == "window_closed_sleeping"] == [3.0, 60]
    assert len(beats) == 3


def test_a_closed_gate_does_not_forgive_a_streak() -> None:
    gate: Iterator[bool] = itertools.chain([True, True, False], itertools.repeat(True))
    _exc, log, slept, _b = _run(
        [RuntimeError("a"), RuntimeError("b"), RuntimeError("c")], gate=lambda: next(gate), secs=lambda: 30.0
    )
    warns = [kw for _l, e, kw in log.lines if e == "run_error_backoff"]
    assert [w["consecutive_failures"] for w in warns] == [1, 2, 3]
    assert slept == [2, 4, 30, 8]  # the closed nap sits between failures 2 and 3


def test_base_exceptions_are_not_retried() -> None:
    def run_once() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_forever(run_once, gate=lambda: True, secs_to_open=lambda: 0.0, log=_Log(), beat=None, sleep=lambda _s: None)


def test_beat_none_runs_without_a_beat() -> None:
    log = _Log()
    with pytest.raises(_Stop):
        run_forever(_script([None]), gate=lambda: True, secs_to_open=lambda: 0.0, log=log, beat=None)
    assert log.lines == []


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"max_failures": 0}, "max_failures"),
        ({"backoff": (0.0, 1.0)}, "backoff"),
        ({"backoff": (2.0, 1.0)}, "backoff"),
        ({"gate_sleep_s": 0.0}, "gate_sleep_s"),
        ({"min_nap_s": -1.0}, "min_nap_s"),
    ],
)
def test_bad_bounds_are_refused_before_the_loop_runs(kw: dict[str, Any], match: str) -> None:
    ran: list[int] = []
    with pytest.raises(ValueError, match=match):
        run_forever(lambda: ran.append(1), gate=lambda: True, secs_to_open=lambda: 0.0, log=_Log(), beat=None, **kw)
    assert ran == []
