"""How the claim gate reads on a health surface. Stdlib only; the SQL is `store.GateStore`.

Three states, and the third is the reason this read exists at all:

    ok           no gate. Workers claim normally.
    maintenance  something (a deploy) is holding the queue on purpose. Enqueues still land as
                 queued and accumulate; the in-flight job finishes; the backlog drains on release.
                 Declared degradation, so a badge says "held" and never "down".
    warn         the gate is still `active` but its lease `until` has passed. Claiming has already
                 resumed (the expiry lives in SQL), so no work is stuck; but its owner stopped
                 renewing without releasing, which means it died or exited part-way. A
                 self-healing failure is still a failure, and this is the only place it shows.

`summarize` is pure over `GateState`. `plane` is the one I/O entry and never raises: a gate it
cannot read is `unknown`, which a health rollup ranks above `ok`, so an unreadable gate is never
mistaken for an open one.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit import savepoint

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

__all__ = ["GateState", "plane", "summarize"]


@dataclass(frozen=True, slots=True)
class GateState:
    """The gate row as read, with the backlog behind it."""

    active: bool  # as written by the setter
    effective: bool  # active and before `until`: what the claim actually honours
    reason: str
    until: dt.datetime | None
    set_by: str
    set_at: dt.datetime | None
    queued: int
    running: int


def summarize(st: GateState | None) -> dict[str, Any]:
    """The health verdict: `status` (ok / maintenance / warn), a `reason` in words, and the facts."""
    if st is None:
        return {"status": "ok", "active": False, "reason": None}
    base = {
        "active": st.active,
        "effective": st.effective,
        "set_by": st.set_by,
        "until": st.until.isoformat() if st.until else None,
        "queued": st.queued,
        "running": st.running,
    }
    if st.effective:
        behind = f"{st.queued} queued behind it" if st.queued else "nothing queued yet"
        waiting = f", waiting on {st.running} running" if st.running else ""
        return {
            **base,
            "status": "maintenance",
            "reason": f"jobs paused for a deploy — {st.reason or 'no reason given'} "
            f"({behind}{waiting}; set by {st.set_by or 'unknown'})",
        }
    if st.active:
        set_at = st.set_at.isoformat() if st.set_at else "an unknown time"
        return {
            **base,
            "status": "warn",
            "reason": f"jobs gate expired without a release — set by {st.set_by or 'unknown'} "
            f"at {set_at} for '{st.reason}'. Claiming resumed when the lease lapsed, but "
            f"its owner stopped renewing without releasing it.",
        }
    return {**base, "status": "ok", "reason": None}


async def plane(session: Any, read: Callable[[Any], Awaitable[GateState | None]]) -> dict[str, Any]:
    """`summarize(await read(session))` inside a SAVEPOINT, or `unknown`; never raises.

    The savepoint is because a health rollup runs every probe in ONE session: a caught SQL error
    still aborts the enclosing transaction, and every probe after this one would then fail too."""
    try:
        async with savepoint(session):
            return summarize(await read(session))
    except Exception as exc:
        return {"status": "unknown", "active": None, "reason": f"probe_error: {type(exc).__name__}"}
