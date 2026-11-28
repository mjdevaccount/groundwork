"""Telemetry hooks: plain callbacks the application wires to its own metrics, never a backend.

Every fetch reports what a consumer needs to watch the provider layer from outside:

- `on_result`: which tier of a fallback chain answered (`ResultEvent.tier`), so the fallback rate
  is a measurable number, plus how fresh the answer was.
- `on_contract_violation`: a vendor payload failed its contract (vendor drift), per provider.
- `on_limiter_wait`: seconds a request waited for a rate-budget permit.
- `on_attempt_failed`: one HTTP attempt failed (it may still be retried).
- `on_quota`: a vendor reported its remaining request quota (adapters that can read one).
- `on_exhausted`: every tier of a fallback chain failed, with the verdict (empty, blind, broken).
- `on_dropped`: an adapter could not build some rows (or nulled a field for range), per reason.

A hook must not break the fetch it observes: an exception raised by a hook is logged on the
`market_ports.hooks` logger and swallowed.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass

import primitives_kit
from market_ports.errors import TierFailure

__all__ = [
    "AttemptFailedEvent",
    "ContractViolationEvent",
    "DroppedEvent",
    "ExhaustedEvent",
    "Hooks",
    "LimiterWaitEvent",
    "QuotaEvent",
    "ResultEvent",
]

_log = logging.getLogger("market_ports.hooks")


@dataclass(frozen=True, slots=True)
class ResultEvent:
    """A fallback chain answered.

    Attributes:
        capability: what was fetched.
        provider: the provider that answered.
        tier: its zero-based position in the chain (0 = the primary answered).
        rows: how many rows it returned.
        freshness: received time minus the newest row's event time; None when no row has one.
        failures: the tiers that failed before it, in order.
    """

    capability: str
    provider: str
    tier: int
    rows: int
    freshness: dt.timedelta | None
    failures: tuple[TierFailure, ...]


@dataclass(frozen=True, slots=True)
class ContractViolationEvent:
    """A vendor payload failed the adapter's contract.

    Attributes:
        provider: whose payload failed.
        capability: what was being fetched.
        detail: one line naming where and what, never the payload.
    """

    provider: str
    capability: str
    detail: str


@dataclass(frozen=True, slots=True)
class LimiterWaitEvent:
    """A request was granted a rate-budget permit.

    Attributes:
        provider: whose budget.
        seconds: how long the request waited for the permit (0.0 when it did not wait).
    """

    provider: str
    seconds: float


@dataclass(frozen=True, slots=True)
class AttemptFailedEvent:
    """One HTTP attempt failed.

    Attributes:
        provider: who was called.
        attempt: the 1-based attempt number.
        status: the HTTP status, or None for a transport failure.
        error: the exception's class name.
    """

    provider: str
    attempt: int
    status: int | None
    error: str


#: The vendor reported its request quota on a response: `primitives_kit.QuotaReading`, the shared
#: shape every budget's `observe` takes (frozen and validated: counts are non-negative, a reset
#: carries a timezone). Fields: provider, allowed, used, available, resets_at, endpoint, refused,
#: category (the vendor's quota bucket, e.g. a market-data versus a trading window).
QuotaEvent = primitives_kit.QuotaReading


@dataclass(frozen=True, slots=True)
class ExhaustedEvent:
    """Every tier of a fallback chain failed.

    Attributes:
        capability: what was fetched.
        verdict: `empty` (the vendors have nothing), `blind` (nobody could look) or `broken`.
        failures: each tier's failure, in order.
    """

    capability: str
    verdict: str
    failures: tuple[TierFailure, ...]


@dataclass(frozen=True, slots=True)
class DroppedEvent:
    """An adapter left vendor data out of its rows: a row it could not build, or a field it nulled.

    Attributes:
        provider: whose payload.
        capability: what was being fetched.
        reason: why (`no_timestamp`, `no_close`, `out_of_range:iv`, ...).
        count: how many rows (or fields) this reason covers in one payload.
    """

    provider: str
    capability: str
    reason: str
    count: int


@dataclass(frozen=True, slots=True)
class Hooks:
    """The callbacks one application wires. Every field is optional; an unset hook costs nothing.

    Attributes:
        on_result: called once per fallback-chain answer.
        on_contract_violation: called once per payload that failed its contract.
        on_limiter_wait: called once per granted rate-budget permit.
        on_attempt_failed: called once per failed HTTP attempt.
        on_quota: called when an adapter reads a vendor quota report.
        on_exhausted: called once per fallback chain that every tier failed.
        on_dropped: called once per reason an adapter left data out of one payload's rows.
    """

    on_result: Callable[[ResultEvent], None] | None = None
    on_contract_violation: Callable[[ContractViolationEvent], None] | None = None
    on_limiter_wait: Callable[[LimiterWaitEvent], None] | None = None
    on_attempt_failed: Callable[[AttemptFailedEvent], None] | None = None
    on_quota: Callable[[QuotaEvent], None] | None = None
    on_exhausted: Callable[[ExhaustedEvent], None] | None = None
    on_dropped: Callable[[DroppedEvent], None] | None = None

    def result(self, event: ResultEvent) -> None:
        """Deliver a `ResultEvent`. Never raises."""
        _call(self.on_result, event)

    def contract_violation(self, event: ContractViolationEvent) -> None:
        """Deliver a `ContractViolationEvent`. Never raises."""
        _call(self.on_contract_violation, event)

    def limiter_wait(self, event: LimiterWaitEvent) -> None:
        """Deliver a `LimiterWaitEvent`. Never raises."""
        _call(self.on_limiter_wait, event)

    def attempt_failed(self, event: AttemptFailedEvent) -> None:
        """Deliver an `AttemptFailedEvent`. Never raises."""
        _call(self.on_attempt_failed, event)

    def quota(self, event: QuotaEvent) -> None:
        """Deliver a `QuotaEvent`. Never raises."""
        _call(self.on_quota, event)

    def exhausted(self, event: ExhaustedEvent) -> None:
        """Deliver an `ExhaustedEvent`. Never raises."""
        _call(self.on_exhausted, event)

    def dropped(self, event: DroppedEvent) -> None:
        """Deliver a `DroppedEvent`. Never raises."""
        _call(self.on_dropped, event)


def _call[E](hook: Callable[[E], None] | None, event: E) -> None:
    if hook is None:
        return
    try:
        hook(event)
    except Exception:
        _log.warning("market-ports hook %r raised; the fetch continues", hook, exc_info=True)
