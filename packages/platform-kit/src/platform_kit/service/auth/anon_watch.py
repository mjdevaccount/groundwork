"""What an UNAUTHENTICATED caller sees, and which surfaces it still reads. Neither job refuses.

REDACTION. A posture endpoint has to answer without a credential (locking the diagnostic behind the
thing it diagnoses makes a misconfiguration unobservable), but the posture carries identities: the
bootstrap owners, and the peer address and user-agent of every would-be-denied caller. `present`
gives an anonymous reader the same KEYS and list lengths with those values masked.

OBSERVATION. A surface that some real origin still reads without a credential cannot be closed
blind; the gate is earned by counting who would be refused. `watches_anonymous` (a route
dependency) and `note` (the same count, for a transport outside the router) never deny; the count
is served by `present` and every sampled hit is a log line.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Request

from .policy import caller_hints, principal_of
from .principal import Principal

log: logging.Logger = logging.getLogger(__name__)

REDACTED = "<redacted>"
#: caller-identifying fields of a would-deny row; `what` embeds the same values as one string
ROW_IDENTITY = ("principal_id", "client_ip", "user_agent", "what")
LOG_EVERY = 50

#: {surface: anonymous reads since this process started}
ANON_READS: Counter[str] = Counter()


def note(surface: str, request: Request, principal: Principal | None) -> None:
    """Count one read of `surface` when the caller is anonymous. A MISSING principal counts as
    anonymous: nothing proved who called. Logs the first hit and every LOG_EVERY-th."""
    if principal is not None and principal.is_authenticated:
        return
    ANON_READS[surface] += 1
    n = ANON_READS[surface]
    if n == 1 or n % LOG_EVERY == 0:
        _, client_ip, user_agent = caller_hints(request)
        log.info(
            "auth: ANONYMOUS-READ %s %s from %s ua=%s (n=%d)",
            surface,
            request.url.path,
            client_ip or "?",
            user_agent[:80] or "?",
            n,
        )


def watches_anonymous(surface: str) -> Callable[..., Principal]:
    """A route dependency counting an anonymous read of `surface`; returns the principal."""

    def _dep(request: Request, principal: Annotated[Principal, Depends(principal_of)]) -> Principal:
        note(surface, request, principal)
        return principal

    return _dep


def present(
    posture: dict[str, Any],
    principal: Principal,
    *,
    owners_key: str = "bootstrap_owners",
    rows_key: str = "would_deny_top",
) -> dict[str, Any]:
    """The posture for THIS caller: `anonymous_reads` and `redacted` added, and for an anonymous
    caller the owner list and the would-deny rows' identities masked. Shape-preserving."""
    out = dict(posture)
    out["anonymous_reads"] = dict(sorted(ANON_READS.items()))
    out["redacted"] = not principal.is_authenticated
    if principal.is_authenticated:
        return out
    out[owners_key] = [REDACTED for _ in posture.get(owners_key) or []]
    out[rows_key] = [
        {k: (REDACTED if k in ROW_IDENTITY and v else v) for k, v in row.items()} for row in posture.get(rows_key) or []
    ]
    return out
