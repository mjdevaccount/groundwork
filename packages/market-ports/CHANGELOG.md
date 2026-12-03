# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`market-ports-vX.Y.Z`.

## [Unreleased]

## [0.21.0]

### Added

- `market_ports.adapters.financedatabase` (extra `reference`: financedatabase, polars), the first
  `INSTRUMENTS` adapter, in the built-in roster as `financedatabase`. One `Instrument` per symbol
  from the first of equities, ETFs, indices, funds, currencies and cryptos that lists it (a
  symbol listed twice in one class answers with its first row; delisted rows excluded); an
  `InstrumentStatus` `not_found` for a symbol no class lists. A class that fails to load is a
  `VendorError` and nothing partial is kept, so `not_found` always means every class was searched.
  The six classes load once per fetcher, off the event loop, under a lock, keeping only the
  columns `COLUMNS` maps (about 130 MB as Polars frames on financedatabase 2.5.2);
  `financedatabase_provider(loader=...)` is the test seam. The library downloads its files from
  GitHub on first use and caches them itself; its retired funds class warns on load
  (`FutureWarning`), which the adapter does not hide.
- `Instrument` reference data, every field optional text: `currency`, `country`, `state`, `city`,
  `sector`, `industry_group`, `industry`, `category_group`, `category`, `family`, `market`,
  `market_cap_class` (a size label, never a number), `isin`, `website`, `summary`.

### Changed

- `Symbol` (every symbols query) also accepts `=` after the first character, so a currency pair
  written `EURUSD=X` is a symbol.

## [0.20.0]

### Added

- `market_ports.labels.invalidation` (re-exported from `market_ports.labels`): a directional read's
  kill rule, stdlib only.
  - `Invalidation(level, margin, kill_side, deadline=None)`, frozen. `validate()` is the grammar:
    a finite level, a finite non-negative margin, `kill_side` in `KillSide` (`above` / `below`), a
    timezone-aware deadline, checked in that order. A `bool` is not a number.
  - `InvalidationError(MarketPortsError, ValueError)`; `reason` names the first missing piece
    (`lacks a concrete level`, `lacks a concrete margin`, `lacks kill_side`, `lacks the clock`,
    `has an unreadable clock`, `has a naive clock`) and the message is `invalidation <reason>`.
  - `kill_price` (`level - margin` below, `level + margin` above); `crossed(price)` is the price
    leg, strictly beyond the kill price; `expired(at)` is at or after the deadline;
    `breached(price, at)` is crossed and not expired.
  - `Invalidation.from_mapping(clause, *, deadline_key="deadline")` reads `level`, `margin`,
    `kill_side` and the deadline (a datetime or an ISO-8601 string) and validates them;
    `deadline_key=None` reads the price leg only.
- `market_ports.vwap.vwap_sigma_series(bars, vwaps)`: the running volume-weighted standard
  deviation of the typical price about a caller-passed running VWAP, point-in-time; None until a
  positive volume is seen or where the VWAP is None.

## [0.19.0]

### Changed

- **Breaking:** `registry` discovers nothing. The package's adapters are a built-in roster
  (`registry.BUILTINS`: `tradier`, `yfinance`, `fred`, `cboe`, `ssga`, `forexfactory`,
  `atlantafed`, in that load order), and `load_registry(plugins=[(name, plugin)])` takes the
  caller's own plugins after it. A provider from another distribution is imported by the host and
  handed in; nothing is read from an installed entry-point group. The `register_providers(register)`
  idiom is unchanged, and `hookimpl` is kept as a marker that returns the function unchanged.
- **Breaking:** `PluginLoadError(detail, *, plugin, stage, group="market_ports")` names the group,
  the plugin and the stage (`PluginStage`: `import`, `register`, `hook`, `duplicate`, `pin`,
  `pending`). The pin selects from the roster; a name the roster does not hold raises at `pin`.
- `Registry.origin`: each loaded plugin's origin (`builtin` or `caller`); every load logs
  `plugins_loaded` at INFO on the `market_ports.registry` logger.

### Removed

- The `market_ports` entry-point group (the package no longer registers its adapters through it),
  `registry.ENTRY_POINT_GROUP`, `ProviderSpec`, `hookspec`, `load_registry(use_entry_points=)`, and
  the `pluggy` dependency.

## [0.18.0]

### Added

- `market_ports.adapters.yahoo`: yfinance's interval and period vocabulary, for a consumer that
  speaks yfinance's strings at its edge.
  - `interval_seconds(name)`: `"5m"` -> 300, the inverse of `INTERVALS` plus `60m` (yfinance's
    other spelling of `1h`); None for an unknown string.
  - `PERIODS` (the `Ticker.history` periods yfinance documents), `MAX_START` (its 1900-01-01 floor
    for `period="max"`) and `period_span(period, *, today)`: a span, None for `max`, `ytd` from
    January 1st of `today` inclusive; any `<n>d|wk|mo|y` is read. `today` is required: nothing
    reads a clock.

## [0.17.0]

### Added

- `market_ports.adapters.atlantafed` (extra `atlantafed`, openpyxl): the Atlanta Fed Market
  Probability Tracker's history workbook as `Capability.RATE_PROBABILITIES`.
  - One `RateDistribution` per observation date and three-month reference window, over the new
    `RateProbabilitiesQuery(start, end)` (observation dates, half-open). Fields: the target range
    in force (`target_low_bps` / `target_high_bps`), the rate's 25th percentile, mean, mode and
    75th percentile in bps, `prob_below_pct` / `prob_above_pct`, and the 25 bp `RateBucket`s;
    `prob_within_pct` and `modal` (ties to the lower range) are derived, None when unpublished.
  - `window_start` is the vendor's `reference_start`, the start of a window, not a meeting date.
  - A moved workbook (an HTML "not found" answered with 200) is re-found from the tracker page,
    same host only, and reported as one `AttemptFailedEvent(error="WorkbookMoved")`; nothing
    better on the page is a `VendorError` naming what the page links.
  - Decoding runs off the event loop; only rows observed inside the query are kept.
  - An unknown field is counted (`unknown_field`), a blank bucket too (`blank_bucket`); two values
    for one statistic, or two target ranges in one window, fail the contract.
- `market_ports.adapters._xlsx`: the openpyxl decoder the workbook adapters share (a named sheet,
  a row filter applied while reading, a caller's inflate cap).

### Fixed

- The SSGA adapter's decoder (now the shared one) resets a sheet's declared dimension before
  reading. openpyxl's read-only mode trusts `<dimension>`, so a file declaring `A1` read as ONE
  row, silently (the tracker workbook declares exactly that over 328,038 rows).

## [0.16.0]

### Added

- `market_ports.incremental.pending_actions(actions, *, basis_asof, window_start)`: the corporate
  actions a stored series has not been proven re-based for, the `actions` that `check_basis`
  expects. With a basis date, those with an ex-date on or after it (ON: the vendor may post a
  day-D action after a day-D re-base, so it stays pending one more run). With none, those inside
  the fetched window. With no window start either (a full fetch), none. `window_start` must be aware.

## [0.15.0]

### Added

- `market_ports.time.events`, standard library only: calendar flags over a consumer's dated events.
  - `DatedEvent(day, kind)`; every kind name (expiry, watched prints, proof kinds) is an argument.
  - `calendar_flags(today, events, *, expiry_kind, watched, proof_kinds, horizon)` returns a frozen
    `CalendarFlags`: the kinds on `today` (`has(kind)`), the next expiry, its distance and whether
    it falls in `today`'s Monday-to-Friday week, and the next watched event and its distance.
  - `calendar_covered`: coverage is proved only by a proof kind (one the live feed alone writes)
    inside `[today, today + horizon]`. Uncovered, `watched_today` and `is_watched_today` are
    None, never an empty "quiet day".
  - `in_pre_event_window(now, events, *, kind, at, days_before=1)`: the days before the next event
    of `kind` and its day until `at`.
  - `third_friday`, `third_fridays(start, end, months=)`, `quarterly_third_fridays`: nominal
    monthly and quarterly expiry dates over a half-open range.
- `Capability.RELEASE_DATES`, `ReleaseDatesQuery(release_ids, start, end)` and the `ReleaseDate`
  row: the dates a statistical release is published, scheduled ones included.
- FRED `release/dates` (`FredReleaseDates`, served by `fred` and `fred_provider`): every page,
  `include_release_dates_with_no_data=true` so a range past today returns the schedule, the
  query's exclusive end sent as FRED's inclusive one, a repeated date one row. Recorded cases in
  `adapters/fred/cases/release_dates.json`.

## [0.14.0]

### Added

- `market_ports.labels`: event-to-outcome labels over bars, stdlib only.
  - `label(events, bars, horizons, *, barriers=None, settle=None, now)` walks each `Event` to a
    `Label`: the raw % return and mark at every horizon (durations, or bar counts for a daily
    series, never a mix), side-aware max favourable / adverse excursion, the first barrier hit
    (`Barriers` in `pct` or `price`, or a per-event `BarrierFn`) with its bar index and minutes,
    and a `Status` (`ok`; `pending` until matured or while late data may still land; `no_data`
    once stale). Every convention is a `SettlePolicy` field: `entry` (given, prior close, next
    close, next open, with `entry_within`), `edges` (`(t0, t0+h]` or `[t0, t0+h)`),
    `mark_buffer` / `mark_fallback`, `settle_lag`, `stale_after`, `tie` (adverse or ambiguous),
    `bar`, `early_touch`, and `session_bound`, which reads the session date in an injected
    `session_tz` (a bound without a zone is refused). `now` is required: nothing reads a clock.
  - `merge_spans` / `tape_spans`: closed time spans merged so a batch reads its bars once per
    merged span. (honesty-stats' `purged_cv.merge_spans` merges integer index spans and joins
    adjacent ones; time spans join only on overlap, and market-ports imports no stats package.)
  - Over a `(ts, high, low)` path: `first_touch` (minutes to the first bar where a running
    excursion reaches its barrier), `signal_excursions` (an `Excursions(mfe_pct, mae_pct,
    time_to_favorable_min)`, unrounded) and `barrier_outcome` (+1 / -1 / 0, None when both
    barriers were reached). `side` is +1 or -1; anything else raises. A missing or non-positive
    reference is None, never 0.
- `market_ports.vwap`: the session VWAP. Typical price x volume over the bars that reported a
  volume; a missing volume is weightless and uncounted, a 0-volume bar counted but weightless, and
  no volume-bearing bar gives None (`session_vwap` returns the bar count beside it;
  `vwap_series` is point-in-time).
- An import-linter contract (`market-analytics-pure`): `labels`, `vwap` and `options` import no
  I/O library and nothing from the provider layer.

## [0.13.0]

### Changed

- **Breaking:** the registry reads no environment variable. `load_registry(pin=...)` is the only
  pin (the shared loader contract's R6 form: None loads every installed plugin, `"a,b"` exactly
  those, `""` none); `MARKET_PORTS_PLUGINS` is no longer read and `registry.PIN_ENV` is gone. A
  consumer that pinned through the environment passes the value itself:
  `load_registry(pin=os.environ.get("MY_PLUGINS"))`.

### Fixed

- Two installed entry points with one name in the `market_ports` group now raise
  `PluginLoadError` naming both targets. The selection kept the last one and dropped the other
  silently. The same target seen twice (one distribution on two paths) is still one plugin.
- `TradierHistory` (and `tradier_provider(calendar=...)`) marks a session bar `partial` until
  that session's REAL close when a `market_ports.time.SessionCalendar` is bound: an early close
  ends the bar at its own bell, where it used to read partial until 16:00 New York. With no
  calendar, or one that cannot load, the bound stays 16:00, so a bar can read partial late but
  never final early.

## [0.12.1]

### Fixed

- `cached_transport` now follows RFC 9111 as documented. hishel 2.0's default (`rfc=False`)
  ignored `Cache-Control` and kept every GET until the storage's TTL, which is none by default:
  a `no-store` response was served from cache and a cached reference read never refreshed.
  `rfc=True` is now passed explicitly, and a test proves both a `no-store` miss and a
  `max-age` hit.

## [0.12.0]

### Added

- `market_ports.options.black_scholes`: Black-Scholes-Merton for a European option, stdlib
  only. `price`, `greeks` (a `Greeks(iv, delta, gamma, theta, vega, rho, vanna, charm)`,
  unrounded), `vanna_charm`, `arb_band` (the no-arbitrage price band) and `implied_vol` (Newton
  with a bisection fallback; a mark outside the band, or a solve that leaves `[lo, hi]`, is None
  rather than a fabricated vol; a bracket that is not `0 < lo < hi` raises). `r` and `q` are
  required keywords: no silent market default. Units follow vendor greek feeds: vega and vanna
  per vol point, theta and charm per calendar day, rho per 1% of rate. Input it cannot price
  is None, never 0. Tested against vollib (a dev-only oracle; it needs numpy/scipy/pandas).

## [0.11.0]

### Added

- `market_ports.options`: the OSI option symbol codec, stdlib only. `encode(root, expiry, right,
  strike)` writes the compact form (`ABC260717C00150000`); `decode(symbol)` reads it or the OCC's
  21-character padded form into `OsiSymbol(root, expiry, right, strike)` (`str()` re-encodes,
  `.padded()` writes the OCC form); `parse` is `decode` with None for a non-symbol (a filter over
  a tape). The strike is an exact `Decimal`: one that is not a whole number of thousandths, not
  positive, or over 99999.999 is refused, never rounded (a rounded strike names another
  contract); a float strike is read through its repr. Roots are 1-6 characters, a letter first.

## [0.10.0]

### Added

- `market_ports.time`: `SessionCalendar(code, tz=...)`, session-day math over one exchange_calendars
  calendar (the new `calendars` extra, `exchange-calendars>=4.13.3`; in `all`). `is_session`,
  `next_session`, `prev_session`, `sessions_in_range`, `schedule` (each session's real bells, aware
  UTC, over exactly the asked window), `bells`, `sessions_between`, `recent_sessions`,
  `is_recent_session`, `day_bounds`, `session_hours`. A guard (`calendar()`) gets None when the
  calendar cannot load and degrades to a Monday-Friday walk; a reporter (`calendar(strict=True)`,
  `sessions_in_range`, `schedule`) gets `CalendarUnavailable` (a `MarketPortsError`), and retries a
  load that failed before. Every lookup checks the calendar's rolling window first: outside it a
  guard degrades, `session_hours` is None and the ranges clip. `schedule` builds a calendar of the
  bound one's class over its window, never a ranged `get_calendar`, so the shared cached calendar
  is never replaced. The pandas 3.1 `Pandas4Warning` exchange_calendars raises while it constructs
  a calendar is silenced around construction only. Importing `market_ports.time` needs no extra.

## [0.9.0]

### Added

- A response-body cap: `FetchContext.max_body` (and `Provider.max_body`, passed through `bind`),
  `MAX_BODY_BYTES` (64 MiB) by default, None for no cap. `request` now reads each body (a redirect
  hop's included) as a stream and refuses one over the cap as a `VendorError`, never retried,
  reported to `on_attempt_failed` as `BodyTooLarge`; the response still reaches the observer and
  its connection is released. The cap counts DECODED bytes, so a compressed body is held to what
  it inflates to (a decompression bomb stops at the cap). A `Content-Length` over the cap is
  refused before the body is read, except on a HEAD, a 204 or a 304, which carry no body. Before,
  a body was read whole into memory whatever its size. The cap bounds `request` (and `get_json` /
  `post_json`) only: a fetcher whose vendor library makes its own requests (yfinance) is outside
  it. A `Provider` refuses a `max_body` below 1.

## [0.8.0]

### Changed

- The package moved into the groundwork workspace (`packages/market-ports`), released by the tag
  `market-ports-vX.Y.Z`. The distribution name (`market-ports`), the import path (`market_ports`),
  the entry-point group and every public name are unchanged: a consumer changes only its source
  URL (README).
- `requires-python` is `>=3.12` (was `>=3.13`): the code uses nothing newer, and the workspace
  suite runs on 3.12, 3.13 and 3.14.
- primitives-kit is named by a direct reference to its release tag
  (`primitives-kit-v0.1.0`), never by a bare name an index would resolve.

### Notes

- The suite now runs under the workspace gates (ruff, import-linter, mypy, pyright
  `--verifytypes`, the coverage floor and the no-consumer-knowledge scan); its import contracts
  live in the workspace `pyproject.toml`. Recorded fixtures use generic symbols.

## [0.7.2]

### Fixed

- yfinance bars: a dead transport for a symbol whose timezone yfinance has not cached is now
  `Unverified` (the chain's `blind`), not a `TypeError`. With no zone cached, yfinance 1.8 falls
  back to `Ticker.info`, which a dead wire leaves None, and `get_history_metadata` raised
  `TypeError` from `k in self.info` outside the evidence rule, so the chain read a vendor outage
  as `ERROR`. A metadata failure tied to a failed request now yields empty metadata and the
  evidence rule decides; one no failed request explains still propagates. Found in a
  fresh container (empty tz cache); the existing dead-transport test passed only because an earlier
  test had cached its symbol's zone.

## [0.7.1]

### Fixed

- yfinance adapter: a process's first fetch no longer imports yfinance on the event loop. The
  bar, fundamentals and earnings fetchers and `stream_quotes` (with its default socket) now await
  `session.import_vendor()` first, which imports `session.VENDOR_MODULES` once per process on a
  worker thread (concurrent cold callers wait on their threads and import once). Before, the
  vendor calls already ran on a worker thread but the import of yfinance (pandas, numpy,
  curl_cffi) ran on the loop: a fresh process measured a 4.7 s loop stall on its first fetch,
  0.18 s after. A missing extra still raises its `ImportError`, and is tried again next call.

## [0.7.0]

### Added

- `Capability.FUNDAMENTALS` (`FundamentalsQuery`, one `Fundamentals` row per symbol: price, market
  cap, shares, average volume, 52-week range, trailing and forward P/E, beta, dividend yields,
  short float, margin, revenue growth; every ratio a fraction) and `Capability.EARNINGS`
  (`EarningsQuery`, half-open on the release's exchange-local date; `EarningsEvent` rows,
  scheduled and reported). Both carry an `InstrumentStatus` when the vendor says a symbol has none.
- The yfinance provider serves both: `YahooFundamentals` (`Ticker.info`) and `YahooEarnings`
  (`get_earnings_dates`), on the adapter's metered session and budget, with the same evidence rule
  as the bar fetchers (a 2xx is found, a 404 is `not_found`, anything unseen is `Unverified`).
  Yahoo's `dividendYield` arrives in percent and is returned as a fraction. The earnings fetcher
  clears yfinance's per-process page memo before each ask, so a long-lived process is not served
  one answer forever. Recorded cases: `yahoo/cases/fundamentals.json`, `yahoo/cases/earnings.json`.
- `adapters.yahoo.stream`: Yahoo's public quote socket (yfinance `AsyncWebSocket`) as `Quote`
  rows (`message_row`, `stream_quotes`); a message that breaks the feed's contract is reported to
  `on_contract_violation` and skipped.
- `adapters.yahoo.tzcache`: `seed_zones` / `cached_zones` over yfinance's own timezone cache, so a
  consumer that keeps zones durably can spare a fresh process one probe request per symbol.
- `Quote.session`: the trading session an update belongs to (`pre`, `regular`, `post`,
  `extended`), None when the vendor does not say.
- `session.ApiAnswer` / `CallObserver.api`: the observer records answers from the non-chart
  endpoints in `session.API_PATHS`.

## [0.6.0]

### Changed

- The budget contract is the shared one from `primitives-kit` (a new dependency, stdlib + pydantic
  only). `Budget` is `primitives_kit.RateBudget` and `QuotaEvent` is `primitives_kit.QuotaReading`
  (same fields, same order); the local copies are gone. `BudgetError`, `BudgetExhausted` and
  `BudgetUnavailable` stay `MarketPortsError`s and are now also the shared types.
- `classify` maps any `primitives_kit.BudgetError` to `FailureReason.BUDGET`, so a budget from
  another library that raises the shared types is BUDGET without a translation.
- `QuotaEvent` validates: a negative count or a reset without a timezone is refused. The Tradier
  adapter reads a negative `X-Ratelimit-*` count as no count (`None`), so such a header still
  never fails a fetch.

## [0.5.0]

### Added

- `BudgetUnavailable`: a rate budget whose store could not answer (unreachable, timed out, a stuck
  lock) raises it instead of granting a permit, and a chain classifies it `FailureReason.BUDGET`
  (blind: nobody looked at the vendor). Before, a budget had only `BudgetExhausted` to say "no
  permit", so a budget that failed closed for any other reason raised its own type and the chain
  classified it `ERROR`, which made an unreachable store read as a broken vendor.
- `BudgetError`, the base of `BudgetExhausted` and `BudgetUnavailable`; `classify` maps the base,
  so both are `BUDGET`.

## [0.4.2]

### Fixed

- Tradier quotes: an unknown symbol that reads as a number is a `DeadSymbol` (or a `not_found`
  status beside the others' quotes), not a `ContractViolation`. Tradier's XML-to-JSON lists such
  a name in `unmatched_symbols` as a JSON number (`20140875`, `1.5`, and `100000.0` for `1E5`;
  `000660` and `TRUE` stay strings, and a list mixes both), and the model took text only, so a
  symbol the vendor merely did not know was reported as the vendor breaking its contract. A
  listed number is matched to the symbol asked for by value.

## [0.4.1]

### Fixed

- Tradier: a `NaN` or infinite price no longer refuses the whole body. Tradier's history carries
  sessions whose open, high and low are the string `"NaN"` beside a real close and volume (seen:
  one session eight months back, on about a quarter of a 1,300-symbol universe). Every optional
  price on a history day, a timesales bar, a quote, a chain contract and a stream frame, and the
  chain greeks that had no range rule (`theta`, `bid_iv`, `ask_iv`, `smoothed_iv`), is now `None`
  on the row and counted as `out_of_range:<field>` (`Hooks.on_dropped`). Before, one such field
  was a `ContractViolation` for the symbol's entire history body, on every fetch whose window
  covered that session, so the symbol stopped receiving new bars at all. A history day whose
  close is `NaN` is left out as `no_close`; a `NaN` strike is still a `ContractViolation`.
- Tradier stream: what a frame's row left out now reaches `Hooks.on_dropped` (capability
  `stream`); the stream built a receipt per frame and never reported it.

## [0.4.0]

### Added

- `market_ports.incremental`, pure functions for fetching incrementally against a store the
  consumer owns: `plan_window(newest=, now=, overlap=, reach=, full=)` -> `FetchWindow(start,
  end, clamped, full)` (the newest stored bar less an overlap, raised to the vendor's reach
  floor, `clamped` saying so; no stored bar is a full fetch); `check_basis(stored=, fetched=,
  actions=, rel_tol=, abs_tol=, skip_newest=True)` -> `BasisCheck(verdict, compared, drifted,
  max_rel_drift)` with verdicts `corporate_action`, `drift`, `not_comparable` (never a pass) and
  `consistent`; `reach_for(reach, interval_s)`.
- `Fetcher.reach`: how far back before now a vendor serves a query's start (one span, a span per
  `interval_s`, or None). `YahooBars.reach` publishes `INTRADAY_REACH`.

### Changed

- yfinance: a start up to `PLAN_GRACE` (one hour) older than an intraday reach is served, so a
  window planned at the reach floor is not refused by the time it is fetched. Every reach still
  sits a day inside Yahoo's stated limit.

## [0.3.1]

### Fixed

- A core-only install on Windows (no system time-zone database) could not import the Tradier
  adapter (`ZoneInfoNotFoundError` for `America/New_York`): `tzdata` is now a dependency there.

## [0.3.0]

Breaking: every capability takes ONE common query, vendor knobs moved to the provider factories,
several capabilities and rows were renamed, and `Budget` is now a protocol. The adapters below
had not been released before this version.

### Added

- `market_ports.queries`: one query model per capability, `QUERY_FOR` (total over
  `Capability`): `BarsQuery(symbols, start, end, interval_s)` (`BarsQuery.daily(...)`),
  `QuotesQuery(symbols)`, `InstrumentsQuery(symbols)`, `ActionsQuery`, `ExpirationsQuery(symbol)`,
  `ChainQuery(symbol, expiration=None)`, `SeriesQuery(series_ids, start, end, as_of=None)`,
  `VintagesQuery`, `WeightsQuery(fund)`, `CalendarQuery(start, end)`. Every range is half-open
  `[start, end)`; each adapter converts at its own edge and filters, and its recorded cases pin
  both boundaries. `Provider` refuses a fetcher whose query model is not the capability's
  (`ProviderMisconfigured`).
- `Fetcher.basis` / `BoundProvider.basis(capability)`, `Bar.adjustment` (required, no default:
  `raw` / `split` / `split_div`), `Bar.adj_close`, `Bar.partial` (an interval not yet ended when
  the vendor answered).
- `FallbackChain`: per-symbol fallback (a later tier is asked only for the symbols earlier tiers
  missed; `Result.tiers`, `Result.missing`; `per_symbol=False` for all-or-nothing); a chain of bar
  tiers on different bases is refused (`ChainMisconfigured`) unless `mixed_basis="per_source"`;
  `AllTiersFailed.verdict` (`empty` / `blind` / `broken`) and `on_exhausted`; `FailureReason`.
- Errors `RateLimited` (with `retry_after_s`), `DeadSymbol`, `Unverified` (zero rows with no
  evidence the vendor answered: `blind`, never empty), `PaginationDrift(ContractViolation)`,
  `ProviderMisconfigured`, `ChainMisconfigured`.
- `Provider(throttle=)`: a `ThrottleDetector` (`(response, now) -> seconds | None`, `now` from
  the bound clock) that recognises a vendor's quota refusal under any status;
  `RetryPolicy.retry_quota_refusals` waits the vendor's reset (capped at `retry_after_max`; a
  stated 0.0 retries now, only `None` takes the default backoff).
- `Provider(query_credentials=)`: a credential the vendor takes in the query string is added by a
  `CredentialTransport` at `bind`, never on a URL the library builds; `RedactQueryFilter` /
  `redact_http_logs()` keep it out of every logger httpx and httpcore write to (`HTTP_LOGGERS`:
  each leaf, since a filter never sees a child's records); `write_cases(secrets=)` refuses a
  cassette containing one.
- `InvalidCredential` (a `MissingCredential`): `bind` strips surrounding whitespace and refuses a
  credential with whitespace, a control character or a non-ASCII character left inside, naming
  it, never its value (an embedded CR/LF reached h11's error text, and from there the retry log;
  a key pasted in curly quotes failed httpx's ASCII header encoding outside every market-ports
  error). A request that cannot be encoded at all is a `VendorError` naming the URL path, never
  retried, so a `FallbackChain` falls through and nothing outside market-ports escapes it.
- `Provider(redirect_hosts=)`: a redirect is followed only to the listed hosts, over https, at
  most `MAX_REDIRECTS` hops; any other redirect, and every `httpx.RequestError`, is a
  `VendorError`.
- `Receipt.drop()` and `Hooks.on_dropped` (`DroppedEvent`): an adapter never leaves a row out or
  nulls a field silently; contract cases assert `expect_dropped`.
- `QuotaEvent.refused` and `QuotaEvent.category`.
- `market_ports.adapters`, five plugins registered through entry points, each with recorded
  contract cases and a local live smoke (`MARKET_PORTS_LIVE=1`):
  - `yfinance` (extra `yfinance`): `bars_daily`, `bars_intraday`, `corporate_actions`;
    `yfinance_provider(auto_adjust=, repair=, rounding=, prepost=, timeout_s=, proxy=)`. The
    adapter runs yfinance over its own metered curl_cffi session: a budget permit per REAL
    request, and every chart answer observed, so a network failure (which yfinance swallows into
    an empty frame) is `Unverified`, a refusal or a non-chart body is `VendorError`, and only a
    chart answer with no prices is `no_data` / `not_found`. The consumer's global
    `hide_exceptions` switch changes none of it, and the process-wide yfinance session, cookie
    and crumb that `Ticker(session=)` swaps are put back after every call. Calls wait for
    yfinance's process lock on the event loop (`loop_lock()`), so a queue of them pins one
    default-executor thread, not one each. Intraday reach checked against Yahoo itself on
    2026-11-11 (1m: inside the last 30 days, at most 8 days a request; the adapter refuses past
    29 days and splits 1m ranges into 7-day requests).
  - `fred`: `fred` (`series` at any ALFRED vintage via `as_of`, `series_vintages`; paging that
    raises `PaginationDrift` on any truncation; a non-numeric value other than FRED's missing
    marker is a contract violation) and `fred_graph` (the keyless latest-vintage CSV, which
    refuses `as_of`). `fred_provider(units=, max_pages=)`.
  - `cboe`: the index history CSVs (`raw`); a symbol with no file (a 404, or the CDN's 403
    `AccessDenied`) is `not_found` only with evidence the CDN is serving: another file in the
    call, or its `REFERENCE_FILE`; every file missing with no such evidence is `Unverified`.
  - `ssga` (extra `ssga`): SPDR daily holdings workbooks (`index_weights`); a corrupt workbook is
    a `VendorError`, a sheet with no `Ticker Symbol:` line or a weighted row after the table's
    blank row a contract violation, an unpublished fund a `DeadSymbol`.
  - `forexfactory`: this week's calendar (`econ_calendar`); a range outside the published week is
    `Unverified`.

### Changed

- Capabilities renamed: `series_observations` -> `series`, `fund_holdings` -> `index_weights`,
  `economic_calendar` -> `econ_calendar`; added `corporate_actions`. Row `SeriesObservation` ->
  `Observation`.
- `Budget` is a protocol (`acquire`, `observe`); the pyrate-limiter implementation is
  `LimiterBudget` (`LimiterBudget.in_memory(rates)`).
- Tradier on the common queries: `QUOTES` takes `symbols`, `OPTION_EXPIRATIONS` and
  `OPTION_CHAIN` take `symbol` (no `expiration` = the nearest listed), `BARS_DAILY` /
  `BARS_INTRADAY` take `BarsQuery` (several symbols, one request each; timesales bounds sent in
  New York time). `tradier_provider(session_filter=, underlying_price=, include_all_roots=)`.
  The vendor-shaped query models are gone.
- Tradier quota: an over-limit request is HTTP 400 `Quota Violation`, never a 429.
  `quota_violation` (the provider's `throttle`) makes it `RateLimited` with the wait until
  `X-Ratelimit-Expiry`, and the default policy retries once the window resets; a stated reset
  outside `(now - 60s, now + 120s]` (`believable_reset`: seconds sent as ms, out of range, long
  past) is treated as unstated, a whole window, and a believed reset waits at least 1 s
  (`MIN_REFUSAL_WAIT_S`: a reset just passed is no reason to retry at once). An ordinary 400 stays a `VendorError`. Every quota report and refusal now reaches the bound budget as well as
  `on_quota` (it reached the hooks only), a refusal with no count as `refused=True,
  available=0` and an unstated reset as one window from now (never dropped, never 1970), each
  tagged with Tradier's bucket (`market` / `trading` / `standard`).
- Tradier quotes: a symbol in `unmatched_symbols` is a `DeadSymbol` when every symbol asked for
  is, else an `InstrumentStatus` `not_found` beside the other quotes.
- Tradier rows: history bars `split`, timesales bars `raw`; a bar with no timestamp, a day with no
  close, and an out-of-range iv / delta / gamma / vega are counted (`no_timestamp`, `no_close`,
  `out_of_range:<field>`); `ChainSnapshot.underlying_price_source` says `last` or `prev_close`;
  a symbol with no bar in range is an `InstrumentStatus` `no_data`.
- `FallbackChain`: an answer made only of `InstrumentStatus` rows is empty (falls through when
  `empty_is_failure`), and the failure detail names each symbol's state.
- A non-2xx answer's `HTTPStatusError` message names the URL path only: the query string (where a
  vendor may carry its key) no longer reaches the exception or stamina's retry log.

## [0.2.0]

### Added

- `market_ports.adapters.tradier`, registered as entry point `tradier`: REST quotes,
  option expirations, option chains (one `ChainSnapshot` per expiry, underlying price stamped),
  timesales (1/5/15-minute bars) and daily history; the market-events WebSocket stream
  (`Trade` and `Quote` rows; extra `ws`, or inject `connect`). Production and sandbox base URLs.
- Tradier quota headers (`X-Ratelimit-*`) reported through `on_quota`; bad or unknown stream
  frames through `on_contract_violation` (capability `stream`), skipped without ending the stream.
- Recorded contract cases for every Tradier fetcher, and a characterisation test pinning the
  option mapping to a reference ingester's output for the same payloads.

### Notes

- Tradier's default retry policy never retries a 429 (the quota window is spent); 5xx and
  transport errors are retried. Default budget 120 requests per minute per process.
- No core API changed.

## [0.1.0]

### Added

- `models`: frozen, `extra="forbid"` rows `Bar`, `Quote`, `Trade`, `OptionQuote`,
  `ChainSnapshot`, `Expiration`, `Instrument`; `Decimal` prices, unknown is `None`, aware UTC
  `ts_event` + `ts_recv`, `source` + `vendor_symbol`, non-finite numbers refused.
- `Fetcher[Q, R]`: `transform_query` -> async `extract` -> pure `transform`, optional `stream`;
  an incomplete subclass is refused at class creation; payload drift raises `ContractViolation`.
- `Provider(name, credential_names, has)` and `BoundProvider` (`Provider.bind`).
- `FallbackChain` -> `Result(rows, tier, provider, freshness, failures)`; a zero-row answer
  falls through by default.
- `RetryPolicy` (stamina; a 429 honours `Retry-After`, capped), `Budget` (pyrate-limiter, bucket
  injected, in-memory default), `FetchContext`, `cached_transport` (hishel, extra `cache`).
- `Hooks`: `on_result` (tier), `on_contract_violation`, `on_limiter_wait`, `on_attempt_failed`,
  `on_quota`.
- `registry`: pluggy `register_providers(register)` over the `market_ports` entry-point group; a
  failed load raises `PluginLoadError`; `MARKET_PORTS_PLUGINS` pins the set.
- `testing`: the recorded-payload contract kit (`ContractCase`, `load_cases`, `check_cases`) and
  `replay_client`.
- Repository scaffold: packaging, CI gate, release workflow.
