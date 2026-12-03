"""Typed market-data ports: rows, fetchers, providers and fallback chains.

The names most code needs are re-exported here; each lives in its own module:

- `models`: `Bar` (with its `Adjustment` basis), `Quote`, `Trade`, `OptionQuote`, `ChainSnapshot`,
  `Expiration`, `Instrument`, `CorporateAction`, `InstrumentStatus`, `Observation`, `SeriesVintage`,
  `ReleaseDate`, `FundHolding`, `CalendarEvent`, `Fundamentals`, `EarningsEvent`,
  `RateDistribution` (with its `RateBucket`s).
- `queries`: the ONE query model per capability (`BarsQuery`, `SeriesQuery`, ...), ranges
  half-open `[start, end)`; every provider serving a capability takes it.
- `adapters`: the public vendor adapters (yfinance, FRED/ALFRED, Cboe, SSGA, ForexFactory, the
  Atlanta Fed probability tracker), each a plugin in the built-in roster; a vendor library is imported only when its adapter first fetches.
- `fetcher`: `Fetcher[Q, R]` (transform_query -> extract -> transform, optional stream), and
  `Fetcher.reach`, how far back the vendor serves.
- `incremental`: pure window planning (`plan_window`) and the overlap basis check
  (`check_basis`) for a consumer whose own store is the cache.
- `provider`: `Provider` (name, credential_names, has) and `BoundProvider`.
- `chain`: `FallbackChain` and its `Result` (rows, tier, freshness).
- `http`: `RetryPolicy` (stamina), `Budget` (pyrate-limiter), `FetchContext`.
- `credentials`: `QueryCredential` (a key the vendor takes in the query string, added below the
  logged URL) and `redact_http_logs` / `RedactQueryFilter` for clients you own.
- `hooks`: `Hooks`, the telemetry callbacks an application wires.
- `registry`: the built-in roster of adapter plugins, then the caller's own; no discovery.
- `testing`: the recorded-payload contract kit.
"""

from importlib.metadata import version

from market_ports.capabilities import Capability
from market_ports.chain import FallbackChain, Result
from market_ports.credentials import HTTP_LOGGERS, QueryCredential, RedactQueryFilter, redact_http_logs
from market_ports.errors import (
    AllTiersFailed,
    BudgetError,
    BudgetExhausted,
    BudgetUnavailable,
    CapabilityMissing,
    ChainMisconfigured,
    ContractViolation,
    DeadSymbol,
    FailureReason,
    InvalidCredential,
    MarketPortsError,
    MissingCredential,
    PaginationDrift,
    PluginLoadError,
    ProviderMisconfigured,
    RateLimited,
    StreamError,
    TierFailure,
    Unverified,
    VendorError,
)
from market_ports.fetcher import Fetcher, Receipt
from market_ports.hooks import DroppedEvent, ExhaustedEvent, Hooks, QuotaEvent
from market_ports.http import Budget, FetchContext, LimiterBudget, RetryPolicy
from market_ports.models import (
    Adjustment,
    AssetClass,
    Bar,
    CalendarEvent,
    ChainSnapshot,
    CorporateAction,
    CorporateActionKind,
    EarningsEvent,
    Expiration,
    Fundamentals,
    FundHolding,
    Instrument,
    InstrumentState,
    InstrumentStatus,
    Observation,
    OptionQuote,
    OptionRight,
    Quote,
    RateBucket,
    RateDistribution,
    ReleaseDate,
    Row,
    SeriesVintage,
    Trade,
)
from market_ports.provider import BoundProvider, Provider
from market_ports.queries import (
    DAILY,
    QUERY_FOR,
    ActionsQuery,
    BarsQuery,
    CalendarQuery,
    ChainQuery,
    EarningsQuery,
    ExpirationsQuery,
    FundamentalsQuery,
    InstrumentsQuery,
    QuotesQuery,
    RateProbabilitiesQuery,
    ReleaseDatesQuery,
    SeriesQuery,
    VintagesQuery,
    WeightsQuery,
)

__version__: str = version("market-ports")

__all__ = [
    "DAILY",
    "HTTP_LOGGERS",
    "QUERY_FOR",
    "ActionsQuery",
    "Adjustment",
    "AllTiersFailed",
    "AssetClass",
    "Bar",
    "BarsQuery",
    "BoundProvider",
    "Budget",
    "BudgetError",
    "BudgetExhausted",
    "BudgetUnavailable",
    "CalendarEvent",
    "CalendarQuery",
    "Capability",
    "CapabilityMissing",
    "ChainMisconfigured",
    "ChainQuery",
    "ChainSnapshot",
    "ContractViolation",
    "CorporateAction",
    "CorporateActionKind",
    "DeadSymbol",
    "DroppedEvent",
    "EarningsEvent",
    "EarningsQuery",
    "ExhaustedEvent",
    "Expiration",
    "ExpirationsQuery",
    "FailureReason",
    "FallbackChain",
    "FetchContext",
    "Fetcher",
    "FundHolding",
    "Fundamentals",
    "FundamentalsQuery",
    "Hooks",
    "Instrument",
    "InstrumentState",
    "InstrumentStatus",
    "InstrumentsQuery",
    "InvalidCredential",
    "LimiterBudget",
    "MarketPortsError",
    "MissingCredential",
    "Observation",
    "OptionQuote",
    "OptionRight",
    "PaginationDrift",
    "PluginLoadError",
    "Provider",
    "ProviderMisconfigured",
    "QueryCredential",
    "QuotaEvent",
    "Quote",
    "QuotesQuery",
    "RateBucket",
    "RateDistribution",
    "RateLimited",
    "RateProbabilitiesQuery",
    "Receipt",
    "RedactQueryFilter",
    "ReleaseDate",
    "ReleaseDatesQuery",
    "Result",
    "RetryPolicy",
    "Row",
    "SeriesQuery",
    "SeriesVintage",
    "StreamError",
    "TierFailure",
    "Trade",
    "Unverified",
    "VendorError",
    "VintagesQuery",
    "WeightsQuery",
    "__version__",
    "redact_http_logs",
]
