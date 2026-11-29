"""run_forever -- a work loop behind an open/closed gate, capped exponential backoff, a failure
ceiling. Extra `[daemon]`: tenacity does the backoff arithmetic and the stop rule.

    forever:
        beat; while the gate is shut: log `closed_event`, nap, beat
        run_once()                    # one session / one refresh window
        success -> the backoff and the failure count reset
        failure -> log `error_event` (err, backoff, consecutive_failures), sleep the backoff, retry
        `max_failures` in a row -> log `ceiling_event` and RAISE the last failure

The ceiling RAISES on purpose: a permanently broken state (a revoked credential, a changed vendor
protocol) must surface as a crash-looping process its supervisor restarts and counts, never as a
reconnect loop that looks alive.

The shut-gate wait sits INSIDE an attempt on purpose: a closed gate does not reset the failure
count or the backoff, so a failure streak that straddles a closed window keeps counting. Moving the
wait outside the attempt would quietly forgive it.

What fails silently here, and what watches it: a wedged `run_once` stops `beat()`, which the
caller wires to a liveness file or gauge (`platform_kit.daemon.heartbeat`) that something OUTSIDE
the process reads; a failure streak is a warning line per attempt and, at the ceiling, an error
line plus the raise. `beat` is a required argument for that reason: pass None only when the
process proves its liveness another way.

The gate is INJECTED: `gate()` says whether the loop may run now and `secs_to_open()` how long
until it may. The library carries no calendar. Sync only: an async loop with this shape would be a
loop nothing calls; it arrives with its first caller.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, NoReturn, Protocol

from tenacity import RetryCallState, Retrying, stop_after_attempt, wait_exponential

if TYPE_CHECKING:
    from collections.abc import Callable

BACKOFF_S = (2.0, 60.0)
MAX_CONSECUTIVE_FAILURES = 10
GATE_SLEEP_S = 60.0
MIN_NAP_S = 5.0


class EventLog(Protocol):
    """A structlog-style logger: an event name and keyword fields (`structlog.get_logger()` is one)."""

    def info(self, event: str, /, **kw: Any) -> object: ...

    def warning(self, event: str, /, **kw: Any) -> object: ...

    def error(self, event: str, /, **kw: Any) -> object: ...


def _seconds(x: float | None) -> float | int | None:
    """A whole-second backoff logs as an int (2, 4, ... 60), the shape a log query matches."""
    return int(x) if x is not None and float(x).is_integer() else x


def run_forever(
    run_once: Callable[[], object],
    *,
    gate: Callable[[], bool],
    secs_to_open: Callable[[], float],
    log: EventLog,
    beat: Callable[[], object] | None,
    backoff: tuple[float, float] = BACKOFF_S,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
    gate_sleep_s: float = GATE_SLEEP_S,
    min_nap_s: float = MIN_NAP_S,
    error_event: str = "run_error_backoff",
    ceiling_event: str = "run_failure_ceiling_exceeded",
    closed_event: str = "gate_closed_sleeping",
    sleep: Callable[[float], None] = time.sleep,
) -> NoReturn:
    """Run `run_once` forever behind `gate`; raise the last failure after `max_failures` in a row.

    backoff=(first, cap): the sleep after failure n is min(first * 2**(n-1), cap). A shut gate naps
    max(min_nap_s, min(secs_to_open(), gate_sleep_s)) and beats between naps. Only an `Exception`
    is retried; a BaseException (KeyboardInterrupt, SystemExit, a cancellation) passes straight out.
    """
    first, cap = backoff
    if max_failures < 1:
        raise ValueError(f"max_failures must be >= 1, got {max_failures!r}")
    if first <= 0 or cap < first:
        raise ValueError(f"backoff must be (first > 0, cap >= first), got {backoff!r}")
    if gate_sleep_s <= 0 or min_nap_s < 0:
        raise ValueError(f"gate_sleep_s must be > 0 and min_nap_s >= 0, got {gate_sleep_s!r}, {min_nap_s!r}")

    def attempt() -> None:
        while True:
            if beat is not None:
                beat()
            if gate():
                break
            nap = min(secs_to_open(), gate_sleep_s)
            log.info(closed_event, seconds=nap)
            sleep(max(min_nap_s, nap))
        run_once()

    def warn(rs: RetryCallState) -> None:
        exc = rs.outcome.exception() if rs.outcome else None
        # `upcoming_sleep`, not `next_action`: at the ceiling no next action exists, and the last
        # warning still names the backoff the streak had reached
        log.warning(
            error_event, err=str(exc), backoff=_seconds(rs.upcoming_sleep), consecutive_failures=rs.attempt_number
        )

    def ceiling(rs: RetryCallState) -> NoReturn:
        warn(rs)
        log.error(ceiling_event, consecutive_failures=rs.attempt_number)
        assert rs.outcome is not None  # a ceiling is only reached by a failed attempt
        rs.outcome.result()  # re-raises the last failure, unchanged
        raise AssertionError("unreachable: a ceiling is only reached by a failure")  # pragma: no cover

    retrying = Retrying(
        stop=stop_after_attempt(max_failures),
        wait=wait_exponential(multiplier=first, max=cap),
        sleep=sleep,
        before_sleep=warn,
        retry_error_callback=ceiling,
    )
    while True:
        retrying(attempt)  # returns on a success, which resets the streak
