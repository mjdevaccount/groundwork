"""The Gmail token refresh must survive a DNS blip and must NOT retry a rejected token.

WHAT THIS PINS, and why it is two tests rather than one. A frequent ingest refreshes the token
on every run, and one container DNS lookup failing (`NameResolutionError`) must not turn into a
whole failed ingest.

Retrying fixes that. Retrying the WRONG class makes things worse: `RefreshError` means the
refresh token itself was rejected (revoked, expired, wrong), and looping on it hammers Google
with a credential it has already refused. `RefreshError` and `TransportError` are SIBLINGS under
`GoogleAuthError`, so a well-meaning widening of the except clause to the base class would pass
the happy-path test and silently introduce that behaviour. Hence the second test: it fails if
the retry ever becomes too generous.

Sleep is injected so these run instantly and so the test can COUNT backoff calls -- a retry test
that actually slept would be a test nobody keeps.
"""

from __future__ import annotations

import pytest
from google.auth.exceptions import RefreshError, TransportError

from content_data.mail.sources.gmail import REFRESH_ATTEMPTS, _refresh_with_retry


class _Creds:
    """Minimal stand-in: fails `fail_times` times with `exc`, then succeeds."""

    def __init__(self, fail_times: int, exc: Exception) -> None:
        self.fail_times = fail_times
        self.exc = exc
        self.calls = 0

    def refresh(self, _request: object) -> None:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc


def test_transient_dns_failure_is_retried_and_succeeds() -> None:
    """The observed failure: one DNS miss, then a normal refresh."""
    creds = _Creds(1, TransportError("Failed to resolve 'oauth2.googleapis.com'"))
    slept: list[float] = []
    _refresh_with_retry(creds, sleep=slept.append)
    assert creds.calls == 2, "a single DNS failure should have been retried once"
    assert slept == [1.0], f"expected one backoff before the retry, got {slept}"


def test_gives_up_after_the_attempt_limit() -> None:
    """A sustained outage must still fail, and say how many attempts it made."""
    creds = _Creds(99, TransportError("dns down"))
    slept: list[float] = []
    with pytest.raises(RuntimeError, match="after 3 transport attempts"):
        _refresh_with_retry(creds, sleep=slept.append)
    assert creds.calls == REFRESH_ATTEMPTS
    # One fewer sleep than attempts: nothing should sleep after the final failure. 1s then 2s is
    # the schedule the hand-rolled loop had before tenacity (B7) -- pinned exactly.
    assert slept == [1.0, 2.0]


def test_a_rejected_token_is_NOT_retried() -> None:
    """RefreshError means the credential was refused. Retrying cannot help and only hammers.

    This is the test that fails if someone widens `except TransportError` to `GoogleAuthError`.
    """
    creds = _Creds(99, RefreshError("invalid_grant: Token has been expired or revoked."))
    with pytest.raises(RefreshError):
        _refresh_with_retry(creds, sleep=lambda _s: None)
    assert creds.calls == 1, f"a rejected refresh token was attempted {creds.calls} times; it must be attempted once"


def test_success_first_time_does_not_sleep() -> None:
    """The overwhelmingly common path must not have acquired a delay."""
    creds = _Creds(0, TransportError("unused"))
    slept: list[float] = []
    _refresh_with_retry(creds, sleep=slept.append)
    assert creds.calls == 1
    assert slept == []
