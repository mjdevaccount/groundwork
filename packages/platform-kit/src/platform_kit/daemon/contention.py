"""retry_contention -- a bounded retry for a write on the contention class and nothing else.
Extra `[daemon]`: tenacity draws the full-jitter wait and holds the stop rule.

WHAT IT BUYS. A `lock_timeout` (or a serialization failure, or a deadlock victim) on ONE attempt
should not permanently discard a write a second attempt would land. Raising `lock_timeout` is the
wrong trade: a writer that waits longer under contention is a lock-queue member and a convoy risk.
Retry-with-backoff is the opposite trade: each attempt still gives up at its own timeout, and the
waiting happens outside the lock queue, where it costs nobody else anything.

WHAT IT RETRIES, read by `platform_kit.sqlkit`:

- `sqlkit.is_contention`: SQLSTATE 55P03 (lock_not_available), 40001 (serialization_failure),
  40P01 (deadlock_detected). Nothing else: a unique or foreign-key violation, a data exception or
  an aborted transaction fails identically on every attempt, and retrying it only triples the log
  noise and spends the caller's time budget proving it. Those surface on the first attempt.
- `sqlkit.is_wire_desync` (on by default, `wire_desync=False` to refuse it): libpq's protocol
  desync, which carries no SQLSTATE. The connection lost its place in the stream, so a NEW
  connection can succeed.

THE CALLER'S CONTRACT: `fn` owns its whole transaction and opens its own connection per call. A
retry that re-ran statements inside a transaction the first attempt had poisoned would fail every
attempt on 25P02, which is not retryable, so the loop would exit on the wrong error and hide the
real one; a desync retried on the same connection would read the same broken stream. A write
retried after a desync may already have been applied by the server, so `fn` must be idempotent
(an upsert on its natural key).

THE WAIT is full jitter, uniform [0, min(max_delay_s, base_delay_s * 2**(n-1))] after attempt n.
Full, not fixed: writers driven off one schedule land together, and a deterministic backoff
re-collides them in lockstep on every attempt.

TELEMETRY. `on_retry(RetryEvent)` runs before each sleep and `on_giveup(RetryEvent)` once when
the attempts run out, then the ORIGINAL exception is re-raised unchanged. A recovered retry leaves
no failed row behind, so `on_retry` is where a consumer counts it. A hook that raises is logged and
ignored: telemetry about a write never changes the write's outcome.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar, cast

from tenacity import RetryCallState, Retrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from platform_kit.sqlkit import is_contention, is_wire_desync

if TYPE_CHECKING:
    from collections.abc import Callable

#: stdlib logging, for a hook that raised (structlog renders it where installed)
log: logging.Logger = logging.getLogger("platform_kit.daemon.contention")

T = TypeVar("T")

MAX_ATTEMPTS = 3
BASE_DELAY_S = 0.5
MAX_DELAY_S = 4.0


@dataclass(frozen=True, slots=True)
class RetryEvent:
    """One failed attempt, as a hook sees it."""

    #: the 1-based attempt that failed
    attempt: int
    max_attempts: int
    error: BaseException
    #: the error's SQLSTATE; None for a wire desync (it has none)
    sqlstate: str | None
    #: True when `error` is the wire-desync class
    wire_desync: bool
    #: the sleep before the next attempt; None on give-up
    delay_s: float | None


def contention_wait(base_delay_s: float = BASE_DELAY_S, max_delay_s: float = MAX_DELAY_S) -> wait_random_exponential:
    """The full-jitter wait `retry_contention` uses, for a caller that composes its own tenacity loop."""
    return wait_random_exponential(multiplier=base_delay_s, max=max_delay_s)


def _event(rs: RetryCallState, max_attempts: int, delay_s: float | None) -> RetryEvent:
    assert rs.outcome is not None  # a hook runs only after an attempt failed
    exc = rs.outcome.exception()
    assert exc is not None
    sqlstate = getattr(exc, "sqlstate", None)
    return RetryEvent(
        attempt=rs.attempt_number,
        max_attempts=max_attempts,
        error=exc,
        sqlstate=sqlstate if isinstance(sqlstate, str) else None,
        wire_desync=is_wire_desync(exc),
        delay_s=delay_s,
    )


def _call(hook: Callable[[RetryEvent], object] | None, event: RetryEvent) -> None:
    if hook is None:
        return
    try:
        hook(event)
    except Exception:
        log.warning("contention_hook_failed attempt=%s", event.attempt, exc_info=True)


def retry_contention[T](
    fn: Callable[[], T],
    *,
    max_attempts: int = MAX_ATTEMPTS,
    base_delay_s: float = BASE_DELAY_S,
    max_delay_s: float = MAX_DELAY_S,
    wire_desync: bool = True,
    on_retry: Callable[[RetryEvent], object] | None = None,
    on_giveup: Callable[[RetryEvent], object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run `fn`, retrying it on the contention class (and the wire desync), bounded.

    Returns `fn`'s result. On give-up, `on_giveup` runs and the last attempt's exception is
    re-raised; a non-retryable exception is raised from the attempt that hit it, with no hook.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be >= 1, got {max_attempts!r}")
    if base_delay_s < 0 or max_delay_s < base_delay_s:
        raise ValueError(f"need 0 <= base_delay_s <= max_delay_s, got {base_delay_s!r}, {max_delay_s!r}")

    def retryable(exc: BaseException) -> bool:
        return is_contention(exc) or (wire_desync and is_wire_desync(exc))

    def before_sleep(rs: RetryCallState) -> None:
        _call(on_retry, _event(rs, max_attempts, rs.upcoming_sleep))

    def giveup(rs: RetryCallState) -> T:
        _call(on_giveup, _event(rs, max_attempts, None))
        assert rs.outcome is not None
        return cast("T", rs.outcome.result())  # re-raises the original

    retrying = Retrying(
        retry=retry_if_exception(retryable),
        stop=stop_after_attempt(max_attempts),
        wait=contention_wait(base_delay_s, max_delay_s),
        sleep=sleep,
        before_sleep=before_sleep,
        retry_error_callback=giveup,
    )
    return retrying(fn)
