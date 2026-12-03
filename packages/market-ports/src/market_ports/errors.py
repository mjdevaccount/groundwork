"""The exceptions market-ports raises. Every one derives from `MarketPortsError`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, get_args

import primitives_kit

__all__ = [
    "AllTiersFailed",
    "BudgetError",
    "BudgetExhausted",
    "BudgetUnavailable",
    "CapabilityMissing",
    "ChainMisconfigured",
    "ContractViolation",
    "DeadSymbol",
    "FailureReason",
    "FetcherDefinitionError",
    "InvalidCredential",
    "MarketPortsError",
    "MissingCredential",
    "PaginationDrift",
    "PluginLoadError",
    "PluginStage",
    "ProviderMisconfigured",
    "RateLimited",
    "StreamError",
    "TierFailure",
    "Unverified",
    "VendorError",
    "Verdict",
    "verdict",
]


class MarketPortsError(Exception):
    """Base class of every market-ports error."""


class FetcherDefinitionError(MarketPortsError, TypeError):
    """A `Fetcher` subclass is incomplete (raised at class creation, never at call time)."""


class ContractViolation(MarketPortsError):
    """A vendor payload did not validate against the adapter's contract: the vendor drifted.

    Attributes:
        provider: the provider whose payload failed.
        capability: the capability being fetched.
        detail: one line naming where and what, never the payload itself.
    """

    def __init__(self, provider: str, capability: str, detail: str) -> None:
        super().__init__(f"{provider}/{capability}: vendor payload broke its contract: {detail}")
        self.provider: str = provider
        self.capability: str = capability
        self.detail: str = detail


class ProviderMisconfigured(MarketPortsError, ValueError):
    """A `Provider` was declared wrong (raised at construction, never at call time)."""


class ChainMisconfigured(MarketPortsError, ValueError):
    """A `FallbackChain` was built from tiers that cannot stand in for each other."""


class PaginationDrift(ContractViolation):
    """A paged answer ended short of what the vendor said it holds: never a complete result."""


class VendorError(MarketPortsError):
    """The vendor answered with an error status the retry policy did not (or could not) absorb.

    Attributes:
        provider: the provider that answered.
        status: the HTTP status, or None for a transport failure.
    """

    def __init__(self, provider: str, message: str, status: int | None = None) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider: str = provider
        self.status: int | None = status


class RateLimited(VendorError):
    """The vendor refused for quota (whatever status it used to say so).

    Attributes:
        retry_after_s: how long the vendor asked us to wait, None when it did not say.
    """

    def __init__(self, provider: str, message: str, status: int | None = None, retry_after_s: float | None = None):
        super().__init__(provider, message, status)
        self.retry_after_s: float | None = retry_after_s


class DeadSymbol(VendorError):
    """The vendor says the symbol does not exist or is delisted.

    Attributes:
        symbol: the canonical symbol.
    """

    def __init__(self, provider: str, symbol: str, message: str = "", status: int | None = None) -> None:
        super().__init__(provider, message or f"{symbol}: no such symbol", status)
        self.symbol: str = symbol


class Unverified(VendorError):
    """Zero rows with no evidence the vendor answered this call (a library that swallows errors)."""


class CapabilityMissing(MarketPortsError, LookupError):
    """A provider was asked for a capability it does not declare in `has`."""


class MissingCredential(MarketPortsError):
    """A provider was bound without one of its `credential_names`."""


class InvalidCredential(MissingCredential):
    """A credential holds whitespace, a control character or a non-ASCII character (refused at `bind`).

    Such a value can never authenticate, and on its way out it breaks the request: h11 refuses a
    header with CR/LF and quotes the offending line, credential included, into the exception that
    retry loggers write. The message names the credential, never its value. A subclass of
    `MissingCredential`: either way the provider has no usable credential by that name.
    """


class BudgetError(MarketPortsError, primitives_kit.BudgetError):
    """The rate budget gave no permit: the request was never sent (classified `FailureReason.BUDGET`).

    Both a `MarketPortsError` and `primitives_kit.BudgetError`, the shared budget tree: the chain
    classifies ANY `primitives_kit.BudgetError` as BUDGET, so a budget from another library that
    raises the shared types needs no translation. Raise one of the two subclasses.
    """


class BudgetExhausted(BudgetError, primitives_kit.BudgetExhausted):
    """The rate budget did not grant a permit within the configured maximum wait."""


class BudgetUnavailable(BudgetError, primitives_kit.BudgetUnavailable):
    """The rate budget's store could not answer (unreachable, timed out, a stuck lock): no permit.

    A budget fails CLOSED: it raises this rather than granting a permit it could not account for.
    Nobody looked at the vendor, so a chain counts it as blind, never as a fault.
    """


#: Where a plugin failed to load (`PluginLoadError.stage`).
PluginStage = Literal["import", "register", "hook", "duplicate", "pin", "pending"]
_PLUGIN_STAGES: frozenset[str] = frozenset(get_args(PluginStage))


class PluginLoadError(MarketPortsError, ImportError):
    """A provider plugin failed to load, or a pinned plugin is not in the roster.

    Attributes:
        group: the registry's name (`market_ports`).
        plugin: the plugin's name (comma-joined for several pinned names that are missing).
        stage: where it failed: `import`, `register`, `hook`, `duplicate`, `pin` or `pending`.
    """

    def __init__(self, detail: str, *, plugin: str, stage: PluginStage, group: str = "market_ports") -> None:
        if stage not in _PLUGIN_STAGES:
            raise ValueError(f"unknown plugin load stage {stage!r}")
        super().__init__(f"plugin {plugin!r} in group {group!r} failed at {stage}: {detail}", name=plugin)
        self.detail: str = detail
        self.group: str = group
        self.plugin: str = plugin
        self.stage: PluginStage = stage

    def __reduce__(self) -> tuple[Any, ...]:
        """Pickle and copy by the constructor's own arguments (the keywords are required)."""
        return (_plugin_load_error, (self.detail, self.plugin, self.stage, self.group))


def _plugin_load_error(detail: str, plugin: str, stage: PluginStage, group: str) -> PluginLoadError:
    return PluginLoadError(detail, plugin=plugin, stage=stage, group=group)


class StreamError(MarketPortsError):
    """A streaming session could not be opened or the vendor sent an error frame."""


class FailureReason(StrEnum):
    """Why one tier did not answer: one classification per failure.

    Members:
        EMPTY: zero rows, and the vendor verifiably answered (a 2xx it parsed).
        DEAD_SYMBOL: the vendor says the symbol does not exist.
        UNVERIFIED: zero rows and NO evidence the vendor answered.
        VENDOR: an error status or a transport failure after retries.
        RATE_LIMITED: the vendor refused for quota.
        BUDGET: the local rate budget gave no permit (exhausted in time, or its store unavailable).
        CONTRACT: the payload failed the adapter's model (vendor drift).
        DRIFT: a paged answer ended short of what the vendor said it holds.
        QUERY: the parameters do not fit the query model (a caller bug).
        ERROR: anything else a fetcher raised that the chain was told to fall through.
    """

    EMPTY = "empty"
    DEAD_SYMBOL = "dead_symbol"
    UNVERIFIED = "unverified"
    VENDOR = "vendor"
    RATE_LIMITED = "rate_limited"
    BUDGET = "budget"
    CONTRACT = "contract"
    DRIFT = "drift"
    QUERY = "query"
    ERROR = "error"


#: What an exhausted chain amounts to: the vendors have nothing, nobody could look, or a fault.
type Verdict = Literal["empty", "blind", "broken"]

_ANSWERED = frozenset({FailureReason.EMPTY, FailureReason.DEAD_SYMBOL})
_FAULT = frozenset({FailureReason.CONTRACT, FailureReason.DRIFT, FailureReason.QUERY, FailureReason.ERROR})


@dataclass(frozen=True, slots=True)
class TierFailure:
    """Why one tier of a fallback chain did not answer.

    Attributes:
        tier: the zero-based position in the chain.
        provider: the provider's name.
        reason: the classification.
        detail: one line, never a payload or a credential.
    """

    tier: int
    provider: str
    reason: FailureReason
    detail: str


def verdict(failures: Sequence[TierFailure]) -> Verdict:
    """What a run of failures amounts to.

    `empty` iff every failure is EMPTY or DEAD_SYMBOL (each vendor verifiably answered);
    `broken` iff any is a schema or caller fault (CONTRACT, DRIFT, QUERY, ERROR); `blind`
    otherwise (UNVERIFIED, VENDOR, RATE_LIMITED, BUDGET: nobody could look).
    """
    reasons = {f.reason for f in failures}
    if reasons & _FAULT:
        return "broken"
    if reasons and reasons <= _ANSWERED:
        return "empty"
    return "blind"


class AllTiersFailed(MarketPortsError):
    """Every tier of a fallback chain failed. `failures` lists each tier's reason in order.

    Attributes:
        capability: what was fetched.
        failures: each tier's failure, in order.
        missing: the symbols no tier answered (per-symbol chains; empty otherwise).
    """

    def __init__(self, capability: str, failures: Sequence[TierFailure], missing: Sequence[str] = ()) -> None:
        summary = "; ".join(f"[{f.tier}] {f.provider}: {f.reason.value} ({f.detail})" for f in failures)
        self.capability: str = capability
        self.failures: tuple[TierFailure, ...] = tuple(failures)
        self.missing: tuple[str, ...] = tuple(missing)
        super().__init__(f"{capability}: every tier failed ({self.verdict}): {summary}")

    @property
    def verdict(self) -> Verdict:
        """`empty`, `blind` or `broken`; see `verdict`."""
        return verdict(self.failures)
