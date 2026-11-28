"""`FallbackChain`: ask tier 0, fall through on failure, and say which tier answered.

Every `Result` carries `tier` (0 = the primary answered), the answering provider and the failures
of the tiers before it, so the fallback rate is a field to count, not a log line to grep.

A tier FAILS when its fetch raises a market-ports error, its query parameters do not validate,
or (by default) it returns zero rows. Every failure gets ONE `FailureReason`; when every tier
fails, `AllTiersFailed.verdict` says what that amounts to (`empty`: the vendors verifiably have
nothing; `blind`: nobody could look; `broken`: a schema or caller fault) and `Hooks.on_exhausted`
hears it once. An answer made only of `InstrumentStatus` rows (the vendor's typed reason for
having no data) is empty: `DEAD_SYMBOL` when every status is `not_found`, `EMPTY` otherwise.

PER-SYMBOL (the default for a query with `symbols`): the next tier is asked for the symbols still
MISSING only, and the answers merge. `Result.tiers` names the tier that answered each symbol and
`Result.missing` the symbols no tier answered (a partial result is returned, never hidden).

BASIS: tiers of a bar capability must state one `Adjustment` (`BoundProvider.basis`), else the
chain refuses to build (`ChainMisconfigured`): a fallback from a split-adjusted tier to a
dividend-adjusted one would change the price series under one call. `mixed_basis="per_source"`
allows it for a consumer that keys rows by `source`.

Cancellation is never swallowed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from pydantic import ValidationError

import primitives_kit
from market_ports.capabilities import Capability
from market_ports.errors import (
    AllTiersFailed,
    ChainMisconfigured,
    ContractViolation,
    DeadSymbol,
    FailureReason,
    MarketPortsError,
    PaginationDrift,
    RateLimited,
    TierFailure,
    Unverified,
    VendorError,
)
from market_ports.fetcher import summarize_validation
from market_ports.hooks import ExhaustedEvent, Hooks, ResultEvent
from market_ports.models import ChainSnapshot, InstrumentState, InstrumentStatus, Row
from market_ports.provider import BoundProvider

__all__ = ["FallbackChain", "Result", "freshness"]

_BARS = frozenset({Capability.BARS_DAILY, Capability.BARS_INTRADAY})


@dataclass(frozen=True, slots=True)
class Result:
    """One answer from a fallback chain.

    Attributes:
        rows: the rows, merged across tiers for a per-symbol answer.
        tier: the highest tier that answered (0 = the primary answered everything).
        provider: that tier's provider name.
        capability: what was fetched.
        freshness: received time minus the newest row's `ts_event`; None when no row has one.
        failures: why each tier did not answer (all or some symbols), in order.
        tiers: the tier that answered each symbol (per-symbol answers; empty otherwise).
        missing: the symbols asked for that no tier answered.
    """

    rows: tuple[Row, ...]
    tier: int
    provider: str
    capability: Capability
    freshness: dt.timedelta | None
    failures: tuple[TierFailure, ...] = ()
    tiers: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    missing: tuple[str, ...] = ()


def _event_times(row: Row) -> list[dt.datetime]:
    if isinstance(row, ChainSnapshot):
        return [q.ts_event for q in row.quotes if q.ts_event is not None]
    ts = getattr(row, "ts_event", None)
    return [ts] if isinstance(ts, dt.datetime) else []


def freshness(rows: Sequence[Row]) -> dt.timedelta | None:
    """The newest row's age when received: `max(ts_recv) - max(ts_event)`, or None if no event time."""
    events = [t for r in rows for t in _event_times(r)]
    if not events:
        return None
    return max(r.ts_recv for r in rows) - max(events)


_BY_TYPE: tuple[tuple[type[Exception], FailureReason], ...] = (
    (RateLimited, FailureReason.RATE_LIMITED),
    (DeadSymbol, FailureReason.DEAD_SYMBOL),
    (Unverified, FailureReason.UNVERIFIED),
    (PaginationDrift, FailureReason.DRIFT),
    (ContractViolation, FailureReason.CONTRACT),
    (VendorError, FailureReason.VENDOR),
    (primitives_kit.BudgetError, FailureReason.BUDGET),  # every budget's refusal, ours or not
    (ValidationError, FailureReason.QUERY),
)


def classify(exc: Exception) -> FailureReason:
    """The one `FailureReason` of an exception a tier raised (most specific type first)."""
    for kind, reason in _BY_TYPE:
        if isinstance(exc, kind):
            return reason
    return FailureReason.ERROR


def _detail(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return summarize_validation(exc)
    text = str(exc).splitlines()[0] if str(exc) else ""
    return f"{type(exc).__name__}: {text}"[:300]


def _statuses(rows: Sequence[Row]) -> list[InstrumentStatus]:
    return [r for r in rows if isinstance(r, InstrumentStatus)]


def _empty(i: int, name: str, rows: Sequence[Row], symbols: Sequence[str] = ()) -> TierFailure:
    statuses = _statuses(rows)
    dead = bool(statuses) and all(s.state is InstrumentState.NOT_FOUND for s in statuses)
    dead = dead and (not symbols or {s.symbol for s in statuses} >= set(symbols))  # every symbol explained
    reason = FailureReason.DEAD_SYMBOL if dead else FailureReason.EMPTY
    if statuses:
        detail = "no data (" + ", ".join(f"{s.symbol}: {s.state.value}" for s in statuses) + ")"
    else:
        detail = "zero rows" + (f" for {', '.join(symbols)}" if symbols else "")
    return TierFailure(i, name, reason, detail[:300])


def _answered(rows: Sequence[Row]) -> set[str]:
    return {s for r in rows if not isinstance(r, InstrumentStatus) and isinstance(s := getattr(r, "symbol", None), str)}


class FallbackChain:
    """Fetch one capability from an ordered list of bound providers.

    Args:
        capability: what every tier is asked for.
        tiers: bound providers, primary first.
        hooks: receives one `ResultEvent` per answer and one `ExhaustedEvent` per exhaustion.
        empty_is_failure: treat a zero-row answer as a failure and fall through (default True).
        retry_on: extra exception types that fall through (reason `ERROR`); market-ports errors
            and query validation errors always do.
        per_symbol: ask later tiers for the missing symbols only (queries with `symbols`, when
            `empty_is_failure`). False = all-or-nothing: one tier answers the whole query.
        mixed_basis: `refuse` (default) or `per_source`; see the module docstring.

    Raises:
        ChainMisconfigured: no tiers, a tier that does not serve `capability`, or bar tiers whose
            basis differs without `mixed_basis="per_source"`.
    """

    def __init__(
        self,
        capability: Capability,
        tiers: Sequence[BoundProvider],
        *,
        hooks: Hooks | None = None,
        empty_is_failure: bool = True,
        retry_on: tuple[type[Exception], ...] = (),
        per_symbol: bool = True,
        mixed_basis: Literal["refuse", "per_source"] = "refuse",
    ) -> None:
        if not tiers:
            raise ChainMisconfigured(f"a fallback chain for {capability} needs at least one tier")
        for t in tiers:
            if not t.serves(capability):
                raise ChainMisconfigured(f"tier {t.name} does not serve {capability}")
        if capability in _BARS and mixed_basis != "per_source":
            bases = {t.name: t.basis(capability) for t in tiers}
            if len(set(bases.values())) > 1:
                named = ", ".join(f"{n}={b.value if b else None}" for n, b in bases.items())
                raise ChainMisconfigured(
                    f"{capability} tiers differ in price basis ({named}); pass mixed_basis='per_source' "
                    "only if rows are kept apart by source"
                )
        self.capability: Capability = capability
        self.tiers: tuple[BoundProvider, ...] = tuple(tiers)
        self.hooks: Hooks = hooks or Hooks()
        self.empty_is_failure: bool = empty_is_failure
        self.per_symbol: bool = per_symbol
        self._fall_through: tuple[type[Exception], ...] = (
            MarketPortsError,
            primitives_kit.BudgetError,  # another library's budget refusal: try the next tier
            ValidationError,
            *retry_on,
        )

    async def fetch(self, params: Mapping[str, Any]) -> Result:
        """Ask the tiers in order; return the first answer (per-symbol: the merged answers).

        Raises:
            AllTiersFailed: no tier answered anything; `verdict` says what that amounts to.
        """
        symbols = params.get("symbols")
        if (
            self.per_symbol
            and self.empty_is_failure
            and isinstance(symbols, list | tuple)
            and all(isinstance(s, str) for s in symbols)
        ):
            return await self._per_symbol(params, [s.strip().upper() for s in symbols])
        return await self._whole(params)

    async def _try(self, i: int, tier: BoundProvider, params: Mapping[str, Any]) -> list[Row] | TierFailure:
        try:
            return await tier.fetch(self.capability, params)
        except self._fall_through as exc:
            return TierFailure(i, tier.name, classify(exc), _detail(exc))

    async def _whole(self, params: Mapping[str, Any]) -> Result:
        failures: list[TierFailure] = []
        for i, tier in enumerate(self.tiers):
            rows = await self._try(i, tier, params)
            if isinstance(rows, TierFailure):
                failures.append(rows)
                continue
            if self.empty_is_failure and not _answered(rows) and len(_statuses(rows)) == len(rows):
                failures.append(_empty(i, tier.name, rows))
                continue
            return self._done(Result(tuple(rows), i, tier.name, self.capability, freshness(rows), tuple(failures)))
        raise self._exhausted(failures, ())

    async def _per_symbol(self, params: Mapping[str, Any], symbols: list[str]) -> Result:
        failures: list[TierFailure] = []
        want = list(dict.fromkeys(symbols))
        rows: list[Row] = []
        statuses: dict[str, InstrumentStatus] = {}
        tiers: dict[str, int] = {}
        for i, tier in enumerate(self.tiers):
            got = await self._try(i, tier, {**params, "symbols": want})
            if isinstance(got, TierFailure):
                failures.append(got)
                continue
            answered = _answered(got) & set(want)
            rows += [r for r in got if getattr(r, "symbol", None) in answered]
            statuses.update({s.symbol: s for s in _statuses(got) if s.symbol not in answered})
            tiers.update(dict.fromkeys(sorted(answered), i))
            want = [s for s in want if s not in answered]
            if want:
                failures.append(_empty(i, tier.name, [statuses[s] for s in want if s in statuses], want))
            if not want:
                break
        if not tiers:
            raise self._exhausted(failures, want)
        rows += [statuses[s] for s in want if s in statuses]
        top = max(tiers.values())
        result = Result(
            tuple(rows),
            top,
            self.tiers[top].name,
            self.capability,
            freshness(rows),
            tuple(failures),
            MappingProxyType(tiers),
            tuple(want),
        )
        return self._done(result)

    def _done(self, result: Result) -> Result:
        self.hooks.result(
            ResultEvent(
                self.capability.value, result.provider, result.tier, len(result.rows), result.freshness, result.failures
            )
        )
        return result

    def _exhausted(self, failures: list[TierFailure], missing: Sequence[str]) -> AllTiersFailed:
        exc = AllTiersFailed(self.capability.value, failures, missing)
        self.hooks.exhausted(ExhaustedEvent(self.capability.value, exc.verdict, exc.failures))
        return exc
