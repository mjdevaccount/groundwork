"""The claim RESOLVER: what turns a stored claim past its horizon into an outcome (content contract 1.2).

A pack (or the host's own pack) contributes a `ClaimResolver` (kind `content_claim_resolver`) for
the claims it knows how to settle. The HOST owns the queue and the store: it reads its due claims,
hands each to `resolve_with` as a `DueClaim`, and writes what comes back. A resolver reads (through
the host's `ports`) and decides; it never writes, so two resolver paths can be compared on the
same read before one replaces the other (the strangler's parity proof).

    index = ResolverIndex(found["content_claim_resolver"].values())   # overlaps refused here
    got = await resolve_with(index, claim, ports={"prices": p}, known_by=now)
    if got is not None:
        await store.resolve(claim.claim_id, got.outcome, score(claim, got))

THE RULES, ONCE:
- **One resolver per (route, kind).** A claim's `route` is the host's queue for it (the family of
  evidence it settles on: an intraday path, daily bars, an event's own return); its `kind` is the
  claim's shape. A resolver declares the routes and kinds it settles; `ANY_KIND` takes every kind
  on its routes. Two resolvers claiming one (route, kind) are refused when the index is built,
  never resolved by registration order.
- **A known route, an unknown kind: `na`.** The route has resolvers but none for this shape, so no
  rule can ever settle it: it leaves the queue ungraded (`NO_RULE`).
- **An unknown route: stays queued, unit degraded.** No resolver at all for a route is a missing
  contribution, not a verdict; grades are write-once, so a wrong `na` could never be taken back.
- **None = not knowable yet.** A resolver returns None while the world has not settled the claim.
  A resolver with a `give_up` turns that into `na` once `known_by` is `give_up` past the claim's
  horizon, so a claim the evidence never reaches cannot hold its queue slot forever.
- **A resolver that raises** marks the unit degraded and leaves the claim queued (None): the next
  run retries it, and the run's record says it ate an error.
- **Scoring is not the resolver's.** `Resolved.matched` is whether the claim came true; None means
  an outcome scored nowhere (`na`, a level never tested). The host scores every `Resolved` one way.

Stdlib only: the queue, the store, the prices and the clock are the host's.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from content_data import observe

__all__ = [
    "ANY_KIND",
    "CLAIM_RESOLVER",
    "NO_RULE",
    "ClaimResolver",
    "DueClaim",
    "Resolved",
    "ResolverIndex",
    "ResolverOverlap",
    "resolve_with",
    "resolver_errors",
]

#: the content-contract kind a pack contributes a ClaimResolver under (content 1.2)
CLAIM_RESOLVER = "content_claim_resolver"
#: a resolver `kinds` entry that takes every claim kind on its routes
ANY_KIND = "*"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class DueClaim:
    """A stored claim past its horizon, as the host hands it to a resolver.

    `claim_id` is the host's row id (as text), `route` the queue it waits in, `subject` / `kind` /
    `asserted_at` / `horizon` / `value` / `value_text` as the producer drafted them (`ClaimDraft`),
    `p` the probability the voice STATED (never one a calibration map wrote), `evidence` the stored
    evidence entries as the producer wrote them, `detail` the host's own extra columns as
    (name, value) pairs."""

    claim_id: str
    route: str
    subject: str
    kind: str
    asserted_at: datetime
    horizon: timedelta
    value: float | None = None
    value_text: str | None = None
    p: float | None = None
    evidence: tuple[Mapping[str, object], ...] = ()
    detail: tuple[tuple[str, object], ...] = ()

    @property
    def horizon_end(self) -> datetime:
        """When the claim's horizon closes: `asserted_at + horizon`."""
        return self.asserted_at + self.horizon

    def get(self, name: str, default: object = None) -> object:
        """One `detail` value by name."""
        return next((v for k, v in self.detail if k == name), default)


@dataclass(frozen=True)
class Resolved:
    """A resolver's verdict: `outcome` (its own vocabulary: held, broke, up, ...), `matched` (did
    the claim come true; None = scored nowhere), and `detail`, what the resolver measured as
    (name, value) pairs for the host to keep (a window it graded on)."""

    outcome: str
    matched: bool | None = None
    detail: tuple[tuple[str, object], ...] = ()


#: no rule can settle this kind on this route: it leaves the queue ungraded
NO_RULE = Resolved("na", None, (("why", "no_rule"),))
_GAVE_UP = Resolved("na", None, (("why", "gave_up"),))


@dataclass(frozen=True)
class ClaimResolver:
    """A settler of stored claims: `resolve(claim, *, ports, known_by)` returns a `Resolved`, or None
    while the outcome is not knowable as of `known_by`. `routes` / `kinds` are what it settles
    (`ANY_KIND` = every kind on its routes); `give_up`, when set, is how long past a claim's
    horizon a None turns into `na`."""

    name: str
    routes: tuple[str, ...]
    kinds: tuple[str, ...]
    resolve: Callable[..., Awaitable[Resolved | None]]
    give_up: timedelta | None = None
    kind: str = CLAIM_RESOLVER


def resolver_errors(r: ClaimResolver) -> list[str]:
    """Why `r` is not a well-formed resolver; empty when it is. Pure."""
    errors: list[str] = []
    if not r.routes or not all(isinstance(x, str) and _SLUG.match(x) for x in r.routes):
        errors.append(f"routes {r.routes!r} must be one or more [a-z0-9_-] slugs")
    if not r.kinds or not all(isinstance(k, str) and k for k in r.kinds):
        errors.append("declares no claim kinds")
    elif ANY_KIND in r.kinds and len(r.kinds) > 1:
        errors.append(f"kinds {r.kinds!r} mix {ANY_KIND!r} with named kinds")
    if not callable(r.resolve):
        errors.append("resolve is not callable")
    if r.give_up is not None and (not isinstance(r.give_up, timedelta) or r.give_up <= timedelta(0)):
        errors.append(f"give_up {r.give_up!r} must be a positive timedelta or None")
    return errors


class ResolverOverlap(ValueError):
    """Two resolvers claim one (route, kind)."""


class ResolverIndex:
    """The resolvers by (route, kind), built once; an overlap is refused here, by name."""

    def __init__(self, resolvers: Iterable[ClaimResolver]) -> None:
        self._by: dict[tuple[str, str], ClaimResolver] = {}
        for r in sorted(resolvers, key=lambda x: x.name):
            for route in r.routes:
                for k in r.kinds:
                    clash = self._by.get((route, k)) or self._overlap(route, k)
                    if clash is not None:
                        raise ResolverOverlap(f"resolvers {clash.name!r} and {r.name!r} both settle {route}/{k}")
                    self._by[(route, k)] = r

    def _overlap(self, route: str, kind: str) -> ClaimResolver | None:
        """A wildcard against a named kind on the same route (either way round) is an overlap."""
        if kind == ANY_KIND:
            return next((r for (ro, _), r in self._by.items() if ro == route), None)
        return self._by.get((route, ANY_KIND))

    @property
    def routes(self) -> frozenset[str]:
        """Every route some resolver settles."""
        return frozenset(route for route, _ in self._by)

    def find(self, route: str, kind: str) -> ClaimResolver | None:
        """The one resolver for (route, kind), or None."""
        return self._by.get((route, kind)) or self._by.get((route, ANY_KIND))


async def resolve_with(
    index: ResolverIndex, claim: DueClaim, *, ports: Mapping[str, Any], known_by: datetime
) -> Resolved | None:
    """Settle `claim` by the one resolver for its (route, kind); see the module rules.

    Returns the `Resolved` to write, or None = leave it queued (not knowable yet, an unknown
    route, or a resolver that raised; the last two mark the unit degraded)."""
    if known_by.tzinfo is None:
        raise ValueError("known_by must be timezone-aware")
    if claim.route not in index.routes:
        observe.degraded(f"claim {claim.claim_id}: no resolver settles route {claim.route!r}")
        return None
    r = index.find(claim.route, claim.kind)
    if r is None:
        return NO_RULE
    try:
        got = await r.resolve(claim, ports=ports, known_by=known_by)
    except Exception as exc:  # the unit records it; the claim is retried next run
        observe.degraded(f"resolver {r.name} on claim {claim.claim_id}: {type(exc).__name__}: {str(exc)[:80]}")
        return None
    if got is None and r.give_up is not None and known_by - claim.horizon_end >= r.give_up:
        return _GAVE_UP
    return got
