# Provider layer: rows, fetchers, providers, the fallback chain, errors, the contract kit

The design record of `market_ports`. The code is the authority where the two disagree; the module
docstrings carry the detail and this file carries the reasons. Usage is in `README.md`, history in
`CHANGELOG.md`.

## Purpose

One typed path from any market-data vendor to rows a consumer can trust. A vendor change fails loud
at the adapter. A quiet vendor is told apart from a broken one. Every result says which tier
answered.

## Why each piece exists

| piece | where | why |
|---|---|---|
| `Bar.adjustment` (required) + `Bar.adj_close` | `models.py` | a split-adjusted bar and a dividend-adjusted bar are otherwise indistinguishable |
| `ThrottleDetector` on `Provider`; `RateLimited` | `provider.py`, `errors.py` | some vendors refuse over-quota with HTTP 400 and a body marker, never 429 |
| `FailureReason`; `AllTiersFailed.verdict`; `Hooks.on_exhausted` | `errors.py`, `hooks.py` | all-empty and all-errored must be two outcomes, and each must fire a hook |
| `Budget` = `primitives_kit.RateBudget` (a Protocol); `LimiterBudget` | `http.py` | the shared budget is the consumer's store (platform-kit `PgWindowBudget`); the in-library one is pyrate-limiter, per process |
| `Hooks.on_dropped` | `hooks.py` | an adapter never drops or nulls a row silently |
| `Capability.CORPORATE_ACTIONS` + `CorporateAction`; `SERIES` + `Observation` | `capabilities.py`, `models.py` | incremental fetching needs actions as rows; reference series need a row type |
| `ChainSnapshot.underlying_price_source` | `models.py` | a `last -> prev_close` fallback must be marked |
| one query type per capability (`QUERY_FOR`) | `queries.py` | a cross-vendor chain cannot work if each vendor's query forbids the other's fields |
| `query_credentials` + `CredentialTransport` | `credentials.py` | a query-string key must never reach a URL httpx logs |

## Public surface (names; the signatures are in the modules)

- Rows (`models.py`): `Row` (`frozen`, `extra="forbid"`, `allow_inf_nan=False`), `UtcDatetime`,
  `Price = Decimal`, `Bar`, `Quote`, `Trade`, `OptionQuote`, `ChainSnapshot`, `Expiration`,
  `Instrument`, `CorporateAction`, `Observation`, `Adjustment` (`RAW`, `SPLIT`, `SPLIT_DIV`).
- Queries (`queries.py`): `BarsQuery`, `QuotesQuery`, `ChainQuery`, `SeriesQuery`; `QUERY_FOR` is
  total over `Capability` and a test proves it.
- `Fetcher[Q, R]` refuses, at class creation, a subclass with no `extract`/`transform`.
  `Fetcher.reach` states how far back the vendor serves each interval.
- `Provider.bind(credentials=, budget=, retry=, hooks=, clock=) -> BoundProvider`;
  `BoundProvider.basis(capability)` is fixed at bind.
- `FallbackChain(capability, tiers, *, hooks, empty_is_failure=True, mixed_basis=..., per_symbol=...)`
  returns `Result(rows, tier, tiers, provider, capability, freshness, failures, missing)` or raises
  `AllTiersFailed` after `on_exhausted`.
- Errors (`errors.py`): `RateLimited(retry_after_s)`, `DeadSymbol`, `ContractViolation`,
  `PaginationDrift(ContractViolation)`, `VendorError(phase)`, `ProviderMisconfigured`,
  `ChainMisconfigured`, `AllTiersFailed(failures).verdict`, `FailureReason` (`EMPTY`, `CONTRACT`,
  `VENDOR`, `RATE_LIMITED`, `BUDGET`, `QUERY`, `DEAD_SYMBOL`, `ERROR`, `UNVERIFIED`, `DRIFT`).
- Loading (`registry.py`): `load_registry`, the built-in roster then the caller's plugins, raises
  (the plugin contract below).
- Contract kit (`testing/`): `ContractCase`, `check_cases`, `replay_client`.

## Invariants

1. **Unknown is `None`.** No adapter writes 0, 1, 100, `""` or "now" for a missing vendor value. A
   fallback that changes meaning (`last -> prev_close`) sets its `*_source` field.
2. **`ts_event` of a `Bar` is the interval START, UTC.** Daily bars: midnight UTC of the session
   date, with `trade_date` set. The contract kit asserts it; there is no per-row edge flag.
3. **`ts_recv` is our clock at receipt** (the injected `clock`), never the vendor's.
   `Result.freshness` is `max(ts_recv) - max(ts_event)`, `None` when no row has an event time.
4. **`adjustment` is a property the ADAPTER asserts from vendor documentation**, pinned by a
   contract case. Tradier `/markets/history` = `SPLIT`; Tradier timesales and quotes = `RAW`;
   Yahoo with `auto_adjust=False` = `SPLIT` plus `adj_close`.
5. **An adapter never drops or nulls a field silently.** A row it cannot build goes to
   `Hooks.on_dropped` with a count and reason; a field nulled for range (iv, greeks) is counted
   under `out_of_range:<field>`.
6. **One classification per failure.** Precedence inside `BoundProvider.fetch`:
   `throttle(response)` not None -> `RateLimited`; vendor says unknown symbol -> `DeadSymbol`;
   pydantic `ValidationError` -> `ContractViolation`; other 4xx/5xx/transport -> `VendorError`;
   zero rows -> `EMPTY` (only the chain turns this into a failure).
7. **Retry rule.** `RateLimited` waits `min(retry_after_s, RetryPolicy.retry_after_max)` through
   stamina's `on=` float return (no jitter applies to it) and counts against `attempts`.
   `DeadSymbol`, `ContractViolation` and `QUERY` are never retried. The budget is acquired on every
   attempt.
8. **Core imports no vendor SDK.** `adapters/<vendor>/` may; each adapter is an extra.
9. **Public-clean.** No consumer names in `src/` or `tests/`; the workspace deny-list
   (`tests/test_no_consumer_knowledge.py` at the groundwork root) scans every package for them.

## Cross-vendor chains

- **One query type per capability, owned by the core.** A fetcher registered under a capability
  with any other query type is refused at `Provider` construction (`ProviderMisconfigured`).
- **Half-open `[start, end)` is the only range convention.** An adapter for an inclusive-end vendor
  converts at its own edge, and its contract cases pin BOTH boundaries.
- **Per-symbol fallback.** Single-symbol vendors iterate inside the adapter. The chain asks the next
  tier for the `missing` symbols only and merges; `Result.tiers` says which tier answered each
  symbol. `per_symbol=False` is all-or-nothing.
- **Vendor knobs at bind time.** Every adapter is a factory with keyword-only, typed options
  (`yfinance_provider(...)`, `tradier_provider(...)`); no option is a query field.
- **A chain refuses tiers whose basis differs** (`ChainMisconfigured`) unless the caller passes
  `mixed_basis="per_source"`, for a consumer whose writer keys rows by source label.
- **Empty needs evidence.** Zero rows are `EMPTY` only with positive evidence the vendor answered
  (a parsed 2xx, or a payload naming the symbol); otherwise `UNVERIFIED`. An SDK that swallows
  transport errors (yfinance's `history()` returns an empty frame for an outage too) cannot report
  `EMPTY` from the frame alone. A separate "is the vendor up" request is not evidence about this
  call.
- **Credentials live in the transport.** Adapters build requests with no credential;
  `CredentialTransport` adds a query-string key on the wire copy only, and `RedactQueryFilter` on
  every httpx/httpcore logger is the second line. Errors, hook events and cassettes carry redacted
  URLs; the recorder refuses a cassette containing a bound credential value.
- **Redirects are pinned.** `follow_redirects` is off; an allowed `(https, host)` set is followed by
  hand up to `MAX_REDIRECTS`, anything else is a `VendorError` before the next request. A credential
  is never re-sent to another host. Every `httpx.RequestError` maps to `VendorError` with `phase`.
- **Silent pagination truncation is a drift error.** A paging adapter ends in "the vendor said no
  more" or `PaginationDrift` (reason `DRIFT`); `max_pages` is a guard that raises, not a limit.

## Failure semantics

| situation | raised / returned | chain reason | verdict if every tier does it |
|---|---|---|---|
| rows returned | `Result` | — | ok |
| zero rows with evidence the vendor answered | `[]` | `EMPTY` | empty |
| vendor: no such symbol | `DeadSymbol` | `DEAD_SYMBOL` | empty |
| zero rows, no evidence | `[]` | `UNVERIFIED` | blind |
| vendor quota refusal (after retries) | `RateLimited` | `RATE_LIMITED` | blind |
| budget wait past `max_wait` / store down | `BudgetExhausted` / `BudgetUnavailable` | `BUDGET` | blind |
| 5xx / transport after retries | `VendorError` | `VENDOR` | blind |
| payload fails the model | `ContractViolation` | `CONTRACT` | broken |
| pagination truncated | `PaginationDrift` | `DRIFT` | broken |
| bad params | pydantic error wrapped | `QUERY` | broken (caller bug) |
| anything else | propagates | — | crash |

`verdict`: `empty` iff every failure is `EMPTY` or `DEAD_SYMBOL`; `broken` iff any is `CONTRACT`,
`DRIFT`, `QUERY` or `ERROR`; `blind` otherwise. A consumer maps `blind` to its own blind state and
never to an empty success; only `empty` may mean "the vendors have nothing".
`empty_is_failure=False` is for capabilities where empty is a true answer (expirations of a symbol
with no options).

Vendor mappings: yfinance `YFRateLimitError` -> `RateLimited(retry_after_s=None)`. Tradier
over-limit is HTTP 400 with `Quota Violation` in the body and `X-Ratelimit-Expiry` in epoch ms; the
detector returns `max(0, expiry_ms/1000 - now)`, and 429 is not in Tradier's `retry_statuses`.
Repeated emptiness becoming a dead symbol is consumer policy.

## Telemetry

The library emits events; the consumer turns them into metrics and watchers.

| event | suggested consumer metric | what should watch it |
|---|---|---|
| `on_result` (tier, provider, rows, freshness) | `market_fetch_total{capability,provider,tier}` | a fallback-rate alert: tier > 0 share over a session |
| `on_exhausted` (verdict) | `market_fetch_exhausted_total{capability,verdict}` | the lane's freshness verdict, plus an alert on `broken` |
| `on_contract_violation` | `market_contract_violations_total{provider,capability}` | a vendor-drift watchdog: any in 24h pages |
| `on_dropped` | `market_rows_dropped_total{provider,capability,reason}` | the same watchdog, WARN |
| `on_attempt_failed`, `on_limiter_wait`, `on_quota` | the budget's own counters | the budget's watcher |

A raising hook is logged and swallowed by design; a contract case proves it does not change the
fetch result.

## Config shape

None in the library beyond defaults: `Provider(...)` literals in each adapter are defaults, and the
consumer overrides through `bind(...)`. The library reads no environment: the plugin pin is the
caller's `load_registry(pin=...)` argument (0.13.0; it read an environment variable before).

## Plugin loading

`load_registry` discovers nothing (0.19.0). It loads the built-in roster (`BUILTINS`, the
package's own adapters, in roster order), then the caller's `plugins` in the order given. A
provider from another distribution is imported by the host and handed in: the one plugin engine
that discovers code from other distributions is the host's (groundwork
`packages/platform-kit/docs/plugins.md`), and a public port does not import it. The rules that
still apply from that loader contract hold here: a fixed order (R2, R10), every failure raises
`PluginLoadError` carrying `group`, `plugin` and `stage` (platform-kit's stage vocabulary, R4), a duplicate names
both plugins (R5), the pin selects (R6), a plugin with no hook is `pending` (R7), and the loaded set
is logged as `plugins_loaded` with each origin (R8). pluggy is not a dependency. A test pins the
roster's names, so an adapter dropped from it fails CI. Known gap: there is no `freeze()`.

## Incremental fetch primitives (`incremental.py`)

Pure, no I/O, clock passed in. The consumer's table is the cache; the consumer owns the cursor, the
policy (overlap, tolerances, cadence of full re-fetches) and the write.

- `plan_window(newest=, now=, overlap=, reach=, full=) -> FetchWindow(start, end, clamped, full)`:
  no stored bar -> `start=None, full=True`; inside reach -> `start = newest - overlap`; beyond reach
  -> `clamped=True`, start = the reach floor; a future `newest` is capped at `now`.
- `check_basis(stored=, fetched=, actions=, rel_tol=, abs_tol=, skip_newest=True) -> BasisCheck`
  with verdict `consistent`, `corporate_action`, `drift` or `not_comparable`. `not_comparable` is a
  verdict, never a pass; a stored close of 0 does not divide by zero; the newest (still forming)
  bar is skipped.
- `Fetcher.reach` is a vendor fact per interval (Yahoo: 1m 7d, 2m-90m 59d, 1h 729d), read with
  `reach_for`.

## Acceptance tests (in `tests/`)

1. `Bar(...)` without `adjustment` raises; each adapter has a contract case asserting its value.
2. A recorded 400 `Quota Violation` with `X-Ratelimit-Expiry` = now+3s -> `RateLimited(~3s)`, the
   retry waits that long, the chain records `RATE_LIMITED`. Must-fire both ways: an ordinary 400 is
   NOT `RateLimited`; a 200 is never inspected into one.
3. `AllTiersFailed.verdict` over the combinations; `on_exhausted` fires exactly once each.
4. Drop accounting: a payload with one timestamp-less bar yields n-1 rows AND `DroppedEvent(count=1)`.
5. `underlying_price_source` is `prev_close` when the quote has no `last`; `None` iff price is None.
6. An unknown vendor field -> `ContractViolation`; the same payload minus the field passes.
7. yfinance: `YFRateLimitError` -> `RATE_LIMITED`; with the transport refusing connections the
   adapter reports `UNVERIFIED`, with a recorded genuine empty response `EMPTY`.
8. The workspace deny-list finds no consumer name in `src/` or `tests/`.
9. Every adapter runs `check_cases` over at least one recorded payload per capability; zero cases fails.
10. One `BarsQuery` runs through two vendors with different native parameters;
    `ProviderMisconfigured` fires for a private query type.
11. Boundaries per adapter: a bar at `start` in, a bar at `end` out.
12. `ChainMisconfigured` on a `SPLIT` + `SPLIT_DIV` chain; it constructs with `mixed_basis="per_source"`.
13. Per-symbol fallback: tier 0 answers 2 of 3 symbols, tier 1 is asked for exactly the third.
14. DEBUG log capture over a fetch with a query-string credential holds no credential value; with the
    filter removed it does (proving the filter is what works).
15. A redirect to an unlisted host raises and sends no second request; `ConnectError`,
    `ReadTimeout` and `TooManyRedirects` each surface as `VendorError`.
16. A two-page payload replayed with the second page missing, or `max_pages=1`, raises `PaginationDrift`.

## Ruled out

| option | why | source |
|---|---|---|
| `extra="allow"` rows, float prices | drift passes silently; float money | OpenBB `provider/abstract/data.py` (2026-11-11) |
| warn-and-continue on a failed provider | a missing vendor looks like a quiet one | OpenBB `provider/registry.py` |
| retry keyed on 429 alone | Tradier never sends it | Tradier rate-limit docs, 2026-11-11 |
| a sentinel price (`UNDEF_PRICE = i64::MAX`) | right for a binary format; in Python rows `None` is the sentinel | databento/dbn `rust/dbn/src/lib.rs` |
| ccxt's `'emulated'` capability value | no consumer needs native vs derived yet | ccxt `ts/src/base/Exchange.ts` |
| a per-row edge-of-bar flag | one fixed convention is cheaper than a field every reader checks | NautilusTrader `crates/model/src/data/bar.rs` |
| dividend-adjusted OHLC as the only copy | a late dividend rewrites history | Lean `CorporateFactorRow.cs` |
| a vendor-side cache library (yfinance-cache) | pins `pandas<3`, patches site-packages | yfinance-cache 0.9.3 |
