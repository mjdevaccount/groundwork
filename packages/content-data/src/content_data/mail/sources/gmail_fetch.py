"""Per-message Gmail fetch policy: skip what Gmail refuses, retry the network, fail on the rest.

WHY. A frequent ingest fetches each listed message with `messages.get(format=full)`. When ONE
message comes back HTTP 400 `failedPrecondition` and the exception escapes the dlt generator, the
whole extract step fails (`PipelineStepFailed`) and none of the other messages land. One unretried
TLS handshake timeout (`_ssl.c: The handshake operation timed out`) fails a whole cycle the same
way.

THREE VERDICTS, decided per exception by `classify`:
  RETRY  the network or Google's side hiccuped: TLS/socket timeouts, connection errors, httplib2
         transport errors, and every HTTP status the google client ITSELF would retry -- 5xx,
         429, 403 rate-limit (`googleapiclient.http._should_retry_response`, the policy behind
         `execute(num_retries=)`, reused rather than re-derived). Bounded by tenacity, the retry
         library this source already uses for token refresh; exhausted = the run fails.
  SKIP   Gmail refused THIS message: 400 (`failedPrecondition`, bad id), 404 (deleted between
         list and get), 410. Retrying cannot help and failing the run punishes every other
         message, so the id is logged, counted in `FetchStats`, and the run moves on. Never
         silent: the count reaches the response, the heartbeat detail and the unit of work.
  FAIL   everything else -- 401/403 auth, a code bug -- still fails the run, as before.

A skip that keeps happening (the same id listed again every 5 minutes for the GMAIL_QUERY
window) is re-tried once per run, which is the cheap and correct thing: Gmail may yet serve it.
"""

from __future__ import annotations

import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import structlog
from google.auth.exceptions import TransportError
from googleapiclient.errors import HttpError
from googleapiclient.http import _should_retry_response  # PRIVATE: see classify()
from httplib2 import HttpLib2Error
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

log: Any = structlog.get_logger("gmail")

#: Per-message refusals. 400 covers `failedPrecondition` (the 11-11 message) and malformed ids;
#: 404/410 a message deleted between `messages.list` and `messages.get`.
SKIP_STATUSES = frozenset({400, 404, 410})

FETCH_ATTEMPTS = 3
FETCH_BACKOFF_S = 1.0  # doubling: 1s, 2s; none after the last

#: DEGRADED needs BOTH: more than this share of attempted fetches skipped, AND at least
#: DEGRADED_MIN_SKIPS of them. The fraction alone is wrong in a quiet window: the denominator is
#: every message GMAIL_QUERY lists, the window is re-fetched every run, and a permanently refused
#: id is re-tried every run -- so ONE stuck message among 4 in `newer_than:7d` reads 25% and would
#: mark every 5-minute row degraded for a week; a flag that is always on carries nothing.
#: One or two stuck ids is the "one bad message" case this module exists to absorb: still counted
#: (`gmail_skipped` on every unit of work, the heartbeat detail), never degraded. Three or more
#: refused AND a fifth of the batch is Gmail (or our request) being wrong about many.
DEGRADED_SKIP_FRACTION = 0.2
DEGRADED_MIN_SKIPS = 3

#: How many skipped ids the summary carries (the count is always exact; the list is bounded so a
#: mass refusal cannot bloat the heartbeat's jsonb detail).
SKIPPED_IDS_SHOWN = 20

_NETWORK_ERRORS: tuple[type[BaseException], ...] = (
    TimeoutError,  # socket.timeout, incl. "_ssl.c:1067: The handshake operation timed out"
    ConnectionError,
    ssl.SSLError,
    HttpLib2Error,
    TransportError,
)


class Verdict(StrEnum):
    RETRY = "retry"
    SKIP = "skip"
    FAIL = "fail"


def _status(exc: HttpError) -> int:
    try:
        return int(exc.resp.status)
    except (AttributeError, TypeError, ValueError):
        return 0


def classify(exc: BaseException) -> Verdict:
    """RETRY / SKIP / FAIL for one exception raised by a Gmail API call. Pure.

    `_should_retry_response` is PRIVATE on purpose: the google client's own retry policy (5xx,
    429, 403 rate-limit reasons), reused rather than re-derived. A rename fails the import LOUDLY
    (every run 500s, nothing lands silently); a behaviour change fails test_classify.
    """
    if isinstance(exc, HttpError):
        status = _status(exc)
        if _should_retry_response(status, exc.content):
            return Verdict.RETRY
        if status in SKIP_STATUSES:
            return Verdict.SKIP
        return Verdict.FAIL
    if isinstance(exc, _NETWORK_ERRORS):
        return Verdict.RETRY
    return Verdict.FAIL


def _error_reason(exc: HttpError) -> str:
    """The machine reason (`failedPrecondition`) when Gmail sent one, else the message text."""
    details = exc.error_details
    if isinstance(details, list):
        for d in details:
            if isinstance(d, dict) and d.get("reason"):
                return str(d["reason"])
    return str(exc.reason or "")[:120]


@dataclass
class FetchStats:
    """What one run's per-message fetches did. `attempted == fetched + len(skipped)` on a run
    that finished; a run that raised leaves it partial, and the exception is the record."""

    attempted: int = 0
    fetched: int = 0
    retries: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)

    @property
    def skip_fraction(self) -> float:
        return len(self.skipped) / self.attempted if self.attempted else 0.0

    def degraded_reason(self) -> str | None:
        """The degraded reason when skips crossed the floor AND the fraction, else None."""
        if len(self.skipped) >= DEGRADED_MIN_SKIPS and self.skip_fraction > DEGRADED_SKIP_FRACTION:
            return (
                f"gmail_skipped_messages: {len(self.skipped)}/{self.attempted} refused (> {DEGRADED_SKIP_FRACTION:.0%})"
            )
        return None

    def summary(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "fetched": self.fetched,
            "retries": self.retries,
            "skipped": len(self.skipped),
            "skipped_ids": [s["msg_id"] for s in self.skipped[:SKIPPED_IDS_SHOWN]],
            "skip_fraction": round(self.skip_fraction, 4),
            "degraded": self.degraded_reason() is not None,
        }


def call_with_retry[T](
    fn: Callable[[], T],
    *,
    what: str,
    stats: FetchStats | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run `fn`, retrying only RETRY-verdict exceptions, FETCH_ATTEMPTS total. Exhausted retries
    and SKIP/FAIL verdicts re-raise the ORIGINAL exception (reraise=True), so the caller still
    classifies what actually happened."""

    def _before_sleep(state: RetryCallState) -> None:
        if stats is not None:
            stats.retries += 1
        exc = state.outcome.exception() if state.outcome else None
        log.warning(
            "gmail_call_retry", what=what, attempt=state.attempt_number, error=f"{type(exc).__name__}: {exc}"[:200]
        )

    retrying = Retrying(
        stop=stop_after_attempt(FETCH_ATTEMPTS),
        wait=wait_exponential(multiplier=FETCH_BACKOFF_S),
        retry=retry_if_exception(lambda e: classify(e) is Verdict.RETRY),
        before_sleep=_before_sleep,
        sleep=sleep,
        reraise=True,
    )
    return retrying(fn)


def fetch_message(
    service: Any,
    msg_id: str,
    stats: FetchStats,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """One `messages.get(format=full)`; None when Gmail refused the message (counted + logged)."""
    stats.attempted += 1
    try:
        msg: dict[str, Any] = call_with_retry(
            lambda: service.users().messages().get(userId="me", id=msg_id, format="full").execute(),
            what=f"messages.get {msg_id}",
            stats=stats,
            sleep=sleep,
        )
    except HttpError as exc:
        if classify(exc) is not Verdict.SKIP:
            raise
        entry = {"msg_id": msg_id, "status": _status(exc), "reason": _error_reason(exc)}
        stats.skipped.append(entry)
        log.warning("gmail_message_skipped", **entry)
        return None
    stats.fetched += 1
    return msg
