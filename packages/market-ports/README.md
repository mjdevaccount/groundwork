# market-ports

Typed market-data ports for Python. Vendor payloads become frozen, strictly validated rows; every
fetch through a fallback chain says which tier answered; retries, rate budgets, plugin discovery
and HTTP caching come from small, well-known libraries rather than hand-rolled loops.

> Status: pre-1.0. A package of the [groundwork](https://github.com/mjdevaccount/groundwork) workspace, released by the tag
> `market-ports-vX.Y.Z`. Pin the tag and the subdirectory:
>
> ```toml
> [tool.uv.sources]
> market-ports = { git = "https://github.com/mjdevaccount/groundwork", tag = "market-ports-v0.18.0", subdirectory = "packages/market-ports" }
> ```
>
> or, for pip: `market-ports @ git+https://github.com/mjdevaccount/groundwork@market-ports-v0.18.0#subdirectory=packages/market-ports`.

## The pieces

| module | what it is | built on |
|---|---|---|
| `models` | `Bar`, `Quote`, `Trade`, `OptionQuote`, `ChainSnapshot`, `Expiration`, `Instrument`: frozen, `extra="forbid"`, `Decimal` prices, unknown = `None` (never 0), `ts_event` + `ts_recv`, `source` + `vendor_symbol` | pydantic 2 |
| `queries` | ONE query model per capability (`QUERY_FOR`): `BarsQuery(symbols, start, end, interval_s)`, `QuotesQuery(symbols)`, `ChainQuery(symbol, expiration)`, ... Every range is half-open `[start, end)`; `Provider` refuses a fetcher with any other query model, so a chain can send one query to every tier | pydantic 2 |
| `fetcher` | `Fetcher[Q, R]`: `transform_query` -> async `extract` -> pure `transform`, optional `stream`. A fetcher with no `extract` is refused when its class is created | (pattern from OpenBB's provider fetchers) |
| `provider` | `Provider(name, credential_names, has={Capability: Fetcher})`; `provider.bind(...)` attaches credentials, client, budget, retry policy, hooks | (ccxt-style capability map) |
| `chain` | `FallbackChain(capability, [bound, ...]).fetch(params)` -> `Result(rows, tier, tiers, provider, freshness, failures, missing)`; per symbol, a later tier is asked only for the symbols earlier ones missed; tiers of a bar capability must share one price basis unless `mixed_basis="per_source"`; an exhausted chain says `empty`, `blind` or `broken` | — |
| `http` | `RetryPolicy` (a 429 honours `Retry-After`; a vendor's own quota refusal, recognised by a `ThrottleDetector`, waits the vendor's reset), the `Budget` protocol (`LimiterBudget` over an injected pyrate-limiter bucket: in-memory, SQLite, Redis or Postgres), `FetchContext`, redirects pinned per provider (https only), query-string credentials injected in the transport at `bind` and redacted from every httpx/httpcore logger (`RedactQueryFilter`, `HTTP_LOGGERS`), credentials with embedded whitespace, control or non-ASCII characters refused at `bind` (`InvalidCredential`), `cached_transport` (extra `cache`) | httpx, stamina, pyrate-limiter, hishel |
| `registry` | `register_providers(register)` plugins: the built-in roster (`BUILTINS`), then the caller's own (`load_registry(plugins=[...])`); nothing is discovered; a failed load raises `PluginLoadError` naming group, plugin and stage; the caller pins the roster (`load_registry(pin="a,b")`), no environment read | — |
| `hooks` | `Hooks(on_result, on_exhausted, on_contract_violation, on_dropped, on_limiter_wait, on_attempt_failed, on_quota)`: callbacks your app wires to its metrics. An adapter never drops a row or nulls a field silently: it is counted through `on_dropped` | — |
| `testing` | the contract kit: recorded payload JSON -> expected rows, plus `replay_client` for `extract` | httpx `MockTransport` |
| `options` | the OSI symbol codec: `encode`, `decode` (compact or OCC-padded), `parse` (None for a non-symbol), `OsiSymbol(root, expiry, right, strike)` with an exact `Decimal` strike; a strike that is not a whole number of thousandths is refused, never rounded. `options.black_scholes`: BSM `price`, `greeks` (+ vanna, charm), `arb_band`, `implied_vol` (None off the no-arbitrage band), `r`/`q` required | stdlib |
| `time` | `SessionCalendar(code, tz=...)`: is a day a session, the next/previous one, sessions in a range, each session's real bells (`Session(day, open, close)`, half days included), sessions between two dates, session hours of a span. Two failure policies: a guard gets None from `calendar()` and degrades to a weekday walk; a reporter (`calendar(strict=True)`, `sessions_in_range`, `schedule`) gets `CalendarUnavailable`. Outside the calendar's window a guard degrades and `session_hours` is None, never a clamp (extra `calendars`) | exchange_calendars |
| `time.events` | calendar flags over the consumer's dated events (`DatedEvent(day, kind)`; every kind name is an argument): `calendar_flags(today, events, expiry_kind=, watched=, proof_kinds=, horizon=)` -> `CalendarFlags` (kinds today, next expiry and its week, the next watched event and its distance); `calendar_covered`, so an empty table is never read as a quiet day (watched flags are None until a proof kind sits inside the horizon); `in_pre_event_window` (the day(s) before an event through its announcement time); `third_fridays` / `quarterly_third_fridays` (nominal expiry dates) | stdlib |
| `labels` | the event-to-outcome walk over bars: `label(events, bars, horizons, settle=SettlePolicy(...), now=...)` -> per event the return at each horizon, side-aware max favourable / adverse excursion, the first barrier hit (`target`, `stop`, `timeout`, `ambiguous`) and its time, and a `Status` (`ok`, `no_data`, `pending`). Every convention is a `SettlePolicy` field (entry, window edges, mark buffer and fallback, settle lag, staleness, ties, early touch, a session bound read in an injected `session_tz`); `now` is explicit, nothing reads a clock. `merge_spans` / `tape_spans` plan one read per merged span. Over a `(ts, high, low)` path: `first_touch` (minutes to the first running-excursion barrier touch), `signal_excursions` (`Excursions`), `barrier_outcome` (+1 / -1 / 0, None when both barriers were reached). A read's kill rule: `Invalidation(level, margin, kill_side, deadline)` with `validate()` (the grammar; `InvalidationError.reason` names the first missing piece), `crossed(price)` (strictly beyond `level -/+ margin`), `breached(price, at)` (crossed before the deadline) and `from_mapping` | stdlib |
| `vwap` | THE session VWAP: typical price x volume over the bars that reported a volume; a missing volume is weightless and uncounted, a 0-volume bar counted but weightless, no volume-bearing bar = None. `session_vwap` returns `(vwap, bars used)`; `vwap_series` is the running, point-in-time series; `vwap_sigma_series(bars, vwaps)` the running volume-weighted standard deviation of the typical price about that VWAP (the unit of a +/- k sigma band) | stdlib |

## Adapters (one roster plugin each)

Every adapter takes its capability's common query; vendor knobs are factory arguments, fixed when
the provider is built, so each tier's price basis is stated once (`Fetcher.basis`).

| plugin | provider(s) | capabilities (basis) | factory knobs | extra | key |
|---|---|---|---|---|---|
| `tradier` | `tradier` | `quotes` (REST + market-events stream), `option_expirations`, `option_chain`, `bars_daily` (`split`), `bars_intraday` 1/5/15 min (`raw`) | `session_filter`, `underlying_price`, `include_all_roots`, `base_url` | `ws` (stream) | `token` |
| `yfinance` | `yfinance` | `bars_daily`, `bars_intraday` (`split`, or `split_div` with `auto_adjust=True`), `corporate_actions`, `fundamentals`, `earnings`; plus a quote stream (`adapters.yahoo.stream`) and a seedable timezone cache (`adapters.yahoo.tzcache`) | `auto_adjust`, `repair`, `rounding`, `prepost`, `timeout_s`, `proxy` | `yfinance` | — |
| `fred` | `fred`, `fred_graph` | `series` (any ALFRED vintage via `as_of`), `series_vintages`, `release_dates` (past and scheduled publication dates); `fred_graph` = keyless latest-vintage CSV | `units`, `max_pages` | — | `api_key` (`fred` only) |
| `cboe` | `cboe` | `bars_daily` (`raw`) from the index history CSVs (VIX family and other Cboe indexes) | — | — | — |
| `ssga` | `ssga` | `index_weights` from the SPDR daily holdings workbook | — | `ssga` | — |
| `forexfactory` | `forexfactory` | `econ_calendar` (this week's file; a range outside it is `Unverified`, never empty) | — | — | — |
| `atlantafed` | `atlantafed` | `rate_probabilities`: one `RateDistribution` per observation date and three-month reference window (rate percentiles in bps, below / above / within the target range, the 25 bp buckets); a moved workbook is re-found from the tracker page and reported as an `AttemptFailedEvent` | `workbook_url` | `atlantafed` | — |
| `financedatabase` | `financedatabase` | `instruments`: one `Instrument` per symbol (asset class, name, exchange, currency, country, sector / industry or fund category and family, ISIN, website, summary) from the first of equities, ETFs, indices, funds, currencies, cryptos that lists it; an `InstrumentStatus` `not_found` for one none lists. The library downloads its files on first use; they load once per provider, off the loop | `loader` (test seam) | `reference` | — |

A symbol a vendor answered for with nothing comes back as one `InstrumentStatus` row (`no_data`:
known, nothing in the range; `not_found`: no such symbol), which a fallback chain treats as
missing and asks the next tier for. Zero rows with no evidence that the vendor answered (yfinance
swallows its own network errors; the adapter watches the wire) is `Unverified`: a chain reads it
as `blind`, never as empty. Canonical symbols map to Yahoo's through one table, `YAHOO_ALIASES`.

## Use

```python
from market_ports import Capability, FallbackChain, Hooks
from market_ports.registry import load_registry

registry = load_registry()  # the built-in roster
hooks = Hooks(on_result=lambda e: print(e.provider, "answered at tier", e.tier))
primary = registry.get("vendor_a").bind(credentials={"token": "..."}, hooks=hooks)
backup = registry.get("vendor_b").bind(hooks=hooks)

chain = FallbackChain(Capability.QUOTES, [primary, backup], hooks=hooks)
result = await chain.fetch({"symbols": ["ABC", "DEF"]})
result.rows, result.tiers, result.freshness  # {"ABC": 0, "DEF": 1}: the backup answered DEF

week = BarsQuery.daily(["ABC"], date(2026, 1, 5), date(2026, 1, 10))  # sessions Mon..Fri, [start, end)
bars = await FallbackChain(Capability.BARS_DAILY, [tradier, yfinance]).fetch(week.model_dump())
```

### Tradier

`tradier` is in the built-in roster, so `load_registry()` loads it.
For the sandbox, build your own: `tradier_provider(name="tradier_sandbox", base_url=SANDBOX_URL)`.

```python
from market_ports.adapters.tradier import TRADIER

async with TRADIER.bind(credentials={"token": token}) as tradier:
    (snapshot,) = await tradier.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC"})  # nearest expiration
    async for row in tradier.stream(Capability.QUOTES, {"symbols": ["ABC"]}):  # Trade and Quote rows
        ...
```

Tradier refuses an over-limit request with HTTP 400 `Quota Violation`, never a 429:
`quota_violation` turns it into `RateLimited` with the wait until `X-Ratelimit-Expiry`, the default
policy retries once the window resets, and the refusal reaches the budget and `on_quota` as a
`QuotaEvent(refused=True, category="market")` even when no count header came with it.

The option mapping is characterised against a reference ingester's own output for the same
recorded payloads (`tests/market_ports_tests/adapters/tradier/cases/characterization.json`); the four deliberate
differences are listed in `market_ports/adapters/tradier/_rows.py` and asserted.

## Write an adapter

```python
class MyQuotes(Fetcher[QuotesQuery, Quote]):  # the capability's common query, nothing else
    query_model = QuotesQuery

    async def extract(self, query, ctx):  # I/O: through ctx (budget + retries + hooks)
        return await ctx.get_json(URL, params={"s": ",".join(query.symbols)})

    def transform(self, query, data, receipt):  # pure: payload -> rows
        return [Quote(symbol=..., vendor_symbol=..., source=receipt.source, ts_recv=receipt.received_at)]


MY_VENDOR = Provider(name="my_vendor", credential_names=("token",), has={Capability.QUOTES: MyQuotes()})


@hookimpl
def register_providers(register):
    register(MY_VENDOR)
```

Hand it to the registry from the code that composes your process,
`load_registry(plugins=[("my_vendor", my_package.plugin)])` (nothing is discovered through entry
points: loading another distribution's code is the host's plugin engine's job), record a payload,
and pin its rows with
`market_ports.testing.check_cases(MyQuotes(), load_cases("cases/quotes.json"))`.

## Develop

From the workspace root (the gates are the workspace's, see its README):

```bash
uv sync --all-groups
uv run pytest -q packages/market-ports/tests
uv run ruff check . && uv run ruff format --check . && uv run lint-imports && uv run vulture
uv run mypy && uv run pyright --verifytypes market_ports --ignoreexternal
```

## License

MIT, see the workspace [LICENSE](https://github.com/mjdevaccount/groundwork/blob/base/LICENSE).
