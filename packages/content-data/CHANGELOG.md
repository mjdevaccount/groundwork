# Changelog: content-data

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`content-data-vX.Y.Z`.

## [Unreleased]

## [1.7.0]

### Added

- The research WEB LOOP (the `research` extra), a declared synchronous LLM plane on the llm-ports
  Chat port: `research.usecases.tool_loop.WebLoop` runs one OpenAI-shaped request through tool
  rounds bounded by a hard wall clock, a punt gate (`is_punt`: an unsearched or ungrounded refusal
  is rejected and a tool round forced), a no-tools synthesis pass (the only pass a
  `response_format` grammar reaches) and a never-blank answer whose `sources` are the URLs it read;
  the answer is stored to research memory, fail open. The consumer supplies a `WebPlane` (its
  role, its prompt pack's `render`, its turn `stream` and a trace `scope`) and REQUIRES `today`.
  `research.usecases.web_tools` binds the consumer's `ToolSpecs` to the five tool handlers
  (`Toolbox`, `WebTools`); `research.domain.web_prompts` holds the loop's measured bounds, the
  loop-only punt phrasebook and the prior-research framing.

### Changed

- `llm-ports` floor raised to 1.35.0 (`call.graders.is_grounded`).

## [1.6.0]

### Added

- The research service's upstream CLIENTS (the `research` extra): `research.adapters.searxng.Searx`
  (`SearchProvider`: GET /search, the cached /config registry that keeps its last good value),
  `research.adapters.crawl4ai.Crawl4ai` (`Renderer`: the JS tier, None to fall back),
  `research.adapters.web_page.WebPage` (`PlainFetch`: the SSRF-guarded direct fetch that re-checks
  EVERY redirect hop, `is_internal_host`, `UserAgents` per host family), `research.adapters.reach.Reach`
  (the /readyz `Probe`: any status is up, a transport error is down) and
  `research.adapters.yahoo_chart.YahooChart` (`MetaFetch`). Each is built on
  `platform_kit.http.sync_client` with the consumer's `RequestCounter` (keyword `counter=`), one
  fixed client label each.
- The `research` extra adds `httpx>=0.28.1`.

## [1.5.0]

### Added

- The research stores' Postgres MIRROR (the `research` extra): `research.domain.mirror_specs`
  (pure: which SQLite tables are copied, in which mode -- incremental by a monotonic watermark,
  or full read plus reconcile for the corpus that rewrites in place -- and how each value
  converts), `research.repositories.mirror_source_repo` (the read side: every store opened
  `mode=ro`, plain identifiers only, the watermark bound the way the source compares it),
  `research.repositories.mirror_repo` (the write side: idempotent upserts keyed on the source's
  primary key, the full-mode reconcile that refuses an empty keep-list, and
  `research.sync_state`, the per-table freshness and last-error row), its idempotent DDL
  `mirror_schema.sql` shipped as package data (`ensure_schema`), and
  `research.usecases.sync_mirror.run_once` (one cycle: each table its own transaction, a failed
  table recorded, reported through `content_data.observe.degraded`, and skipped). The connection,
  the loop and the liveness beat are the consumer's.
- The `research` extra adds `psycopg>=3.2`.

## [1.4.0]

### Added

- `content_data.research.mcp` (the `research` extra): a research middleware's model-free routes as
  one remote MCP endpoint. `domain.identity` (fail-closed config; the ledger caller is the verified
  proxy identity, never a tool argument), `domain.bounds` (the tools' JSON-schema bounds and the
  relay's limits), `usecases.relay` (`Relay`: gated, timed, one `tool_call` log line per call that
  carries a query hash, never the query), `usecases.readiness` (200 only when the middleware takes
  the bearer AND the key set verifies), `routers.guard` (`AccessGuard`, ASGI: 403 without a
  verified assertion, the caller stamped on the scope), `routers.tools` (`build_server`: `search`,
  `reddit`, `evidence`), `routers.app` (`build_app`). The server's name, instructions and any tool
  description, the token verifier, the upstream adapter, extra hosts and origins, and the
  readiness-gated heartbeat are injected by the consumer.
- The `research` extra adds `fastapi`, `mcp>=2.3.0` (the SDK's `mcp.server.mcpserver`) and
  `pydantic`.

### Changed

- The platform-kit pin moves to `platform-kit-v0.40.0`.

## [1.3.0]

### Added

- `content_data.research.usecases` (the `research` extra): the web-research mechanism behind
  ports. `ports` (`SearchProvider`, `Rerank`, `Ledger`, `PageCache`, `Renderer`, `PlainFetch`);
  `Search` (lanes, recency window, zero-under-a-time-filter retry, rerank with the authority prior,
  canonical-URL dedup, one ledger row per call), `SearchText`, `Fetcher` (the one fetch path: SSRF
  refusal, two cache tiers, two fetch tiers), `Evidence` and `evidence_spans` (dated spans, no
  model), `Knowledge`, `MemoryRecall` / `SignalsSearch` (age-decayed local recall), `Inflight`
  (observe and cancel), `Quotes`, `readiness`, `rerank_meter`. Rerank and recall failures mark
  `content_data.observe.degraded`; nothing here reads a clock zone, an environment or a vendor.
- The consumer's policy is injected, never held: `Search(..., today=, parked=)` takes the calendar
  day that ends a recency window (a UTC host is a day ahead of a US-session evening) and the
  parked-engine table; `evidence_spans.within_recency(hits, days, today, asof=None)`;
  `SearchText(..., caller=)` names the ledger caller (default `model`, the auto-read is
  `<caller>_enrich`).

### Changed

- `LedgerRepo.write` and the `Ledger` port take `(kind, provider, **LedgerFields)`: the field list
  is declared once, in `research.domain.ledger`. Keyword calls are unchanged.
- The pip pin on platform-kit moves to `platform-kit-v0.37.0`, the code uv installs.

## [1.2.0]

### Added

- `content_data.research` under the new `research` extra (structlog): the local SQLite stores of a
  web-research service and their pure domain. `research.repositories`: `StorePaths`, `LedgerRepo`
  (every metered call; the query is hashed, never stored; `metrics()` emits `research_ledger_up 0`
  and nothing else when the ledger cannot be read, plus a newest-call timestamp so a ledger that
  stops advancing is visible from outside), `FetchCacheRepo`, `KnowledgeRepo`, `MemoryRepo` and
  `SignalsFtsRepo`. `research.domain`: `chunking`, `lanes`, `policy`, `text`. Stdlib `sqlite3`
  only; every store degrades instead of raising when it cannot open. `research.domain` joins the
  `content-core-is-light` import contract.

### Changed

- The pip pin on platform-kit moves to `platform-kit-v0.36.0`, the code uv installs.

## [1.1.2]

### Fixed

- `rows_as_dicts` (and so `SqlRepository._rows`) needs only iteration of the result again. 1.1.1
  called `fetchmany`, which a real `Result` has but a host's iterable test double does not; every
  such double failed with `AttributeError`. The bounded inline head is now taken with
  `itertools.islice` over the same iterator whose tail goes to the worker thread.

### Changed

- The pip pin on platform-kit moves to `platform-kit-v0.33.0`, the code uv installs.

## [1.1.1]

### Fixed

- `SqlRepository._rows` no longer holds the event loop for a long result. The result is already
  buffered when `execute` returns, so building the dicts is pure CPU: 5.3M rows held a web service's
  loop for 19.5s. The first `INLINE_ROWS` (2000) rows are converted on the loop and the rest in a
  worker thread (`asyncio.to_thread`); a short result never pays the thread hop. The same conversion
  is public as `repositories.base.rows_as_dicts(result)`.

### Changed

- The pip pin on platform-kit moves to `platform-kit-v0.32.0`, the code uv installs.

## [1.1.0]

### Added

- `sources.telegram` and the `telegram` extra (Telethon): a public channel read as a logged-in user
  over MTProto, which a channel switching its web preview off cannot stop. `fetch_since(api_id=,
  api_hash=, session=, channel=, min_id=, since=, limit=, client_factory=None)` returns
  `ChannelMessage(id, date, text)`s oldest first (ids past `min_id`, else posts after a tz-aware
  `since`); `read_channel(client, ...)` does the read over any `ChannelClient` (the slice of
  `telethon.TelegramClient` it calls). The module never logs in: the host hands in a `StringSession`
  string made once by an interactive login.
- `TelegramNotAuthorized`: raised for EVERY shape of a session Telegram no longer honours -- an empty
  credential (before any client is built), `is_user_authorized()` False on connect, and the 401
  family (SESSION_REVOKED, AUTH_KEY_UNREGISTERED, ...) or 406 AUTH_KEY_DUPLICATED mid-read
  (`session_refused()`), chained from Telethon's error. It never reads as "no new messages". Any
  other error propagates as Telethon raised it; the client disconnects either way.
- Text-less posts (a bare photo, a service message) are skipped and COUNTED:
  `observe.note(telegram_fetched=, telegram_textless=)`.

### Changed

- The pip pin on platform-kit moves to `platform-kit-v0.31.0`, the code uv installs.
- The docstring of `market` names `llm_ports.market.load_packs`, not the removed `adapters.pluggy`
  (docs only, #98).

## [1.0.0]

### Removed

- The deprecated `content_data` entry-point hooks (`register_sources`, `register_packs`) and the
  module that declared them (`registry.hookspecs`, with `hookimpl`). The registry discovers nothing:
  a host's own kinds and prompt-pack roots are BUILT-INS, and code from another distribution arrives
  through the pack path (`content_source_kind`, `content_prompt_packs`) -- the one door platform-kit
  owns (platform-kit `docs/plugins.md`, invariant 6).
- `Plugins.via_hooks` (it named the plugins still on the hooks; none were left), `plugins.installed()`
  and `plugins.CORE_BUILTINS`.
- The `pin` and `extra_plugins` / `extra` arguments of `plugins.discover`, `loader.load` and
  `configs.load_config`: with no entry-point group there is nothing to pin or add.

### Changed

- `plugins.discover(*, builtins=(), pack_report=None)`: a built-in is a `(name, contributions)` pair,
  `contributions` an iterable of `SourceKind` and `PromptPacks` (was a pluggy plugin object). A
  contribution of any other type, a non-iterable, or two built-ins with one name raises
  `ContentPluginError` (stage `register` / `duplicate`). The core's own kinds come first, named
  `plugins.CORE` (`kinds.builtin_kinds()` replaces the `register_sources` hook implementation).
- `configs.load_config` takes `builtins=` (added after the configuration's own).
- The same meaning for a pack's `content_config` `builtins`: `(name, contributions)` pairs, no longer
  pluggy plugin objects. The ledgered type (`Sequence[tuple[str, object]]`) is unchanged, so the
  contract stays 1.13; a pack still handing a plugin object is refused at boot, loudly.
- A built-in `PromptPacks` with `golden` is refused (the golden hand-off arrives by the pack path).
- The pip pin on platform-kit moves to `platform-kit-v0.23.0`, the code uv installs.

### Migration

- `pin=` / `extra_plugins=`: drop them.
- A built-in plugin object with `@hookimpl register_sources(register)`: hand in
  `(name, (SourceKind(...), ...))` instead; a `register_packs` root becomes `PromptPacks(name, root)`.
- An entry point in the `content_data` group: ship it as a pack contribution instead.

## [0.19.0]

### Added

- The CONTENT contract 1.13 (a minor: only adds; strangler step S8, a second publisher's items are
  served). New kind `content_item_reader`: `items.ItemReader(name, sources, items)`, a pack's read of
  its STORED items over the source ids it names -- `items(source, *, subject, limit, ports)` returns
  `items.ItemRow(item_id, received_at, title=None)`s newest first. Before it, a host's item read was a
  constant naming one source and a call into one pack's repository, so a second pack's items could be
  declared, normalized and filtered and still never served.
- `content_data.items`: `ITEM_READER`, `reader_errors` (a name or source that is not a slug, no
  sources, a source twice, a non-callable read), `reader_errors_across` (one source claimed by two
  readers), `reader_for(readers, source)` (the owner, or None: unknown, never empty) and
  `sources_read(readers)`. `check` refuses one whose name is not its key's name, and two readers
  claiming one source across packs. `ItemRow` is recorded under the ledger's `values`.

## [0.18.0]

### Added

- The CONTENT contract 1.12 (a minor: only adds; strangler step S8, item quality as data). New kind
  `content_item_filter`: `filters.ItemFilter(name, sources, reasons=(), refuse=None, clean=None)`, a
  pack's item-quality rule over the source ids it names -- a body `clean` and/or a
  `refuse(item, raw) -> reason` drawn from a closed set of declared reasons. `raw` is the record the
  normalizer read, so a rule may use a field the item does not carry. Before it, each pack's gate
  lived inside its ingest code and nothing could count refusals by reason.
- `content_data.filters`: `ITEM_FILTER`, `filter_errors` (a name or source that is not a slug, no
  sources, neither refuse nor clean, a non-callable rule, a refuse with no declared reasons),
  `apply(item, raw, filters) -> FilterVerdict` (every clean, then every refusal; the first refusal
  wins; an undeclared reason or a clean that changed more than the body is an error that keeps the
  item). `check` refuses one whose name is not its key's name.
- `conformance` / `assert_conformant` take an optional `filters=` (default none: unchanged for every
  caller): a filter naming a source the registry does not declare is a finding, and `apply` runs over
  every fixture record. A refused fixture is not a finding; a broken rule on one is.

## [0.17.0]

### Added

- The CONTENT contract 1.11 (a minor: only adds; strangler step S7, retrieval corpora as data). New
  kind `content_rag_corpus`: `rag.corpus.RagCorpus(name, sources, label, space=None)`, the store
  `source` tags a pack's corpus owns, a display label and the embedding space it is served from.
  Before it, which tags were whose lived in a constant in the deep pack's search module.
- `content_data.rag.corpus`: `RAG_CORPUS`, `corpus_errors` (a name that is not a slug, no or
  malformed or repeated source tags, no label, a blank space), `corpus_errors_across` (one source
  tag claimed by two corpora), `sources_of(corpora, *names)` (the tags a scoped search reads; an
  unknown name raises, never an empty scope) and `owner_of_source`. `check` refuses one whose
  name is not its key's name, and a shared tag across packs, so a search scoped to one corpus can
  never answer from another's documents.
- Not carried yet, on purpose: the document walk that feeds the store and the per-source chunk
  header (it re-embeds). Each enters as a defaulted field appended in the minor that first uses it.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.11. A pack pinning `content = "1.0"` to `"1.10"` still loads.

## [0.16.0]

### Changed

- Requires platform-kit 0.8.0 (`platform-kit-v0.8.0`): its `WatchdogSpec` carries `kind` and `name`.

### Added

- The CONTENT contract 1.10 (a minor, no new kind): `content_probe`'s `WatchdogSpec` gains `kind`
  and a `name` property (platform-kit 0.8.0), so a contributed probe crosses the pack loader. 1.9's
  spec had neither and `platform_kit.packs` refused every one; the 1.9 tests built the pack report
  by hand and never crossed the loader. `probe_errors` refuses a spec whose `kind` is not
  `content_probe`.
- `test_pack_loader_conformance`: one synthetic pack contributes a sample of EVERY kind in `KINDS`
  through `platform_kit.packs.survey` (installed-shape manifest + pluggy plugin), then `check`. A
  kind added without a sample, or one the loader refuses, fails here before any host meets it.

## [0.15.0]

### Added

- The CONTENT contract 1.9 (a minor: only adds; strangler step S6, a pack's detectors as data). New
  kind `content_probe`: a `platform_kit.watch.spec.WatchdogSpec` whose id is the contribution's key.
  The watchdog contract already IS the declaration (closed status vocabulary, p2/p3 only,
  observe-only, `watches` refs), so the kind adds no second spelling of it; the host registers every
  contribution in its one `WatchRegistry`, so runner, dedup memory and pager are shared.
- `content_data.probes`: `PROBE`, `probe_errors(spec)` (an id that is not a kebab-case slug, no
  description, no callable probe), and `WatchdogSpec`, `Probe`, `Status` re-exported so a pack
  imports one package. `check` refuses a spec whose id is not its key's name. The owner and
  `watches` kinds are the HOST's vocabulary and stay with its registry (proven by a test).
- `Probe` (what a probe returns) is recorded in the ledger's `values`.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.9. A pack pinning `content = "1.0"` to `"1.8"` still loads.
- `contract_shape`: an EMPTY dict or list from a `default_factory` is a stable default (`{}` / `[]`
  on every platform, process and seed), which `Probe.metrics` needs; a filled one is still refused.

## [0.14.1]

### Fixed

- `api.LoopState.runs` is per stage (`dict[str, Any] | None`: each stage's last scheduled run, or
  None), the shape a host's loop registry reports; 0.14.0 typed it `int`, which refused every real
  row with a run trace.

## [0.14.0]

### Added

- The core content API (`content_data.api`): the reads every content pack gets without writing a
  route. Pydantic response models (`ClaimsBySubject`, `TrackRecord`, `Voices`, `Loops`, `Items`,
  `Probes` and their rows), the core path table (`CORE_PATHS`, `core_paths(prefix)`, default
  `/content`), the OpenAPI 3.1 fragment pydantic emits for them (`openapi_fragment`), committed as
  `core-api.json` and held to the live one by the tests (`python -m content_data.api --write`).
- `path_collisions(pack_paths, prefix)`: a pack's own paths EXTEND the API; one that redefines a
  core path (parameter names aside) or another pack's path is named, for the host to refuse at boot.
- A host row maps in with `Model.model_validate(row)`: columns beyond the model are dropped, never
  passed through, and `subject` also reads a `symbol` column. Models, not a kind: the content
  contract stays 1.8.

## [0.13.0]

### Added

- The CONTENT contract 1.8 (a minor: only adds; the generics a core content API needs, publisher
  as data). New kind `content_publisher`: `content_data.publishers.Publisher(name, voice_prefix,
  prompt_root, prompt_overrides, branding, source_binding=None)` -- who a pack publishes AS. One
  pack may declare several; a second publisher is configuration, not code.
- `publisher_errors(p)`: a name that is not a slug, a voice prefix that is not dot-separated
  `[a-z0-9-]` slugs (`claims.valid_prefix`), an empty prompt root, override or branding entries
  that are not non-empty string pairs, an empty source binding.
- `publisher_errors_across(publishers, prompt_roots, source_kinds)`; `check` holds the set to it at
  boot: a `prompt_root` naming no `content_prompt_packs` contribution, an override id the root does
  not ship (`<id>/pack.yaml`), two voice prefixes that collide (equal, or one a dotted prefix of the
  other) across packs, and a `source_binding` naming no declared `content_source_kind`.
- `owner_of(publishers, voice)`: the publisher a voice id lives under, unique once the set holds.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.8. A pack pinning `content = "1.0"` to `"1.7"` still loads.

## [0.12.0]

### Added

- The CONTENT contract 1.7 (a minor: only adds; strangler step S3b, learning loops). New kind
  `content_learning_loop`: `content_data.loops.LoopSpec`, one learning loop declared as data --
  five stage `Slot`s (predict, resolve, score, consume, surface), each naming what implements it
  and, when it writes rows, the `schema.table` and timestamp column a host's probe counts. The
  host joins every contribution into its one loop registry.
- `LoopSpec` refuses a malformed spec at construction: an id that is not a kebab-case slug, a
  status outside `STATUSES`, a `closed` / `operator_only` loop missing a stage, a
  `learned_not_applied` loop with no score or consume slot, a `half` loop with no `notes`. `domain`
  is a free slug: the host keeps its own list. `window_h(session_floor_h=)` takes the host's
  session floor, so the library knows no calendar. `Slot.work_name`, `Slot.on_demand`,
  `LoopSpec.probed`, `missing`, `claimed_tables`.
- `loop_errors(spec)`; `check` holds a `content_learning_loop` contribution to it and to its
  key's name. One id from two packs is the pack loader's own refusal (one key, two providers).
- `loops.Slot` is recorded in the ledger's `values`.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.7. A pack pinning `content = "1.0"` to `"1.6"` still loads.

## [0.11.0]

### Added

- The CONTENT contract 1.6 (a minor: only adds; strangler step S5c-1, the grounding counter), no
  new kind. `ClaimProducer.abstains`: the abstention names a producer's counts may carry, a
  DEFAULTED field appended (empty = declares none, counts pass through as before).
- `write_claims` splits the declared counts out of `ClaimRun.counts` into `ClaimRun.abstained`
  (a defaulted field; `as_dict` stays flat, so its keys are unchanged). A count key that says
  `abstain` but is not declared marks the run degraded, naming it: a renamed check would otherwise
  move its refusals to a name nobody charts. Drafts are unaffected.
- `valid_abstain(name)`: snake_case slugs, `abstain` one of them (`abstain_neutral`,
  `flow_abstain_no_tape`). `check` refuses a producer declaring a name that is not one, or one
  name twice.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.6. A pack pinning `content = "1.0"` to `"1.5"` still loads.

## [0.10.0]

### Added

- The CONTENT contract 1.5 (a minor: only adds; strangler step S5b). New kind
  `content_market_actions`: `content_data.market.MarketActions(name, module)`, where `module` is a
  pluggy plugin whose `market_actions()` hook returns the pack's llm-ports action registry
  (`llm_ports.adapters.pluggy`). A content pack's work-market producers reach the host's dispatcher
  through the contract, never through an import of the pack's internals.
- `market_builtins(found)`: every contribution as `(name, module)` pairs in name order, the shape
  llm-ports' `load_packs(builtins=)` takes. One module contributed under two names raises
  `MarketOverlap`. `market_errors(m)`: a contribution name, and a callable `market_actions` hook.
- `check` holds a `content_market_actions` contribution to `market_errors` and its key's name, and
  refuses one module contributed twice, across packs.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.5. A pack pinning `content = "1.0"` to `"1.4"` still loads.

## [0.9.0]

### Added

- The CONTENT contract 1.4 (a minor: only adds; strangler step S5a). No new kind:
  `PromptPacks` (kind `content_prompt_packs`) gains `golden`, a DEFAULTED field appended
  (`None` = the manifests say it all), so every 1.0-1.3 contribution still holds. It maps a pack id
  to a `content_data.golden.Golden(output, prepare=None, extra=None, role=None)`: the output type
  the producer passes, the item as fired, row graders beyond the role's call graders, and the role
  the producer fires when it is not the manifest's. `Golden` is recorded in the ledger's `values`.
- `golden_index(contributions)`: one pack id -> Golden map over every contribution, in order. A
  pack id claimed by two contributions raises `GoldenOverlap` naming both, never last-wins.
- `golden_errors(golden)`: the hand-off's shape (string pack ids, `Golden` values, callable
  `output`, `prepare` / `role` None or callable, `extra` None or a mapping of names to callables).
- `check` holds `PromptPacks.golden` to `golden_errors`, refuses an entry naming a pack the root
  does not ship (`<root>/<pack id>/pack.yaml`), and refuses one pack id with entries from two
  contributions, across packs.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.4. A pack pinning `content = "1.0"` to `"1.3"` still loads.

## [0.8.0]

### Added

- The CONTENT contract 1.3 (a minor: only adds). New kind `content_entity_resolver` (strangler step
  S4, entities), a `content_data.entities.EntityResolver(name, axis, reasons, resolve)`:
  `resolve(mention, *, context, as_of)` returns the `Entity(axis, key, display)` the mention names,
  or a `Refused(axis, reason)` with a reason the resolver DECLARED in `reasons`. Pure: what it needs
  to know arrives in `context`. Both value types are recorded in the ledger's `values`.
- `EntityIndex(resolvers)`: one resolver per axis; two on one axis raise `EntityOverlap`, never
  settled by registration order. `check` refuses the overlap across packs, naming both.
- `resolve_entity(index, axis, mention, *, context=None, as_of=None)`: never guesses and never
  raises for a resolver's fault. No resolver for the axis (`no_resolver`), a raise
  (`resolver_error`), an undeclared reason (`undeclared`) or an answer that is not an `Entity` on its
  own axis with a key (`bad_answer`) is a counted refusal, and marks the unit degraded.
- `tally(answers)`: `resolved` and every refusal by its reason.
- `parity(pairs, same_reason=)`: an old path's answers against a new path's, one pair per mention:
  `equal`, `key_diff`, `new_refusal`, `new_accept`, `reason_diff`, `blind`, and each side's tally.
  A pair with no answer on either side is BLIND, and a verdict with a blind pair is not green: two
  failed reads never count as a match.
- `check` holds an `EntityResolver` to its kind (its name is its key; the axis and every reason are
  `[a-z0-9_-]` slugs; at least one reason, none of the dispatcher's own; `resolve` callable) and
  refuses it from a pack pinning `content` below 1.3.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.3. A pack pinning `content = "1.0"` to `"1.2"` still loads.

## [0.7.0]

### Added

- The CONTENT contract 1.2 (a minor: only adds). New kind `content_claim_resolver` (strangler step
  S2, grading), a `content_data.resolvers.ClaimResolver(name, routes, kinds, resolve, give_up=None)`:
  `resolve(claim, *, ports, known_by)` returns a `Resolved(outcome, matched, detail)`, or None while
  the outcome is not knowable as of `known_by`. A claim reaches it as a `DueClaim` (claim_id, route,
  subject, kind, asserted_at, horizon, value, value_text, p, evidence, detail). Both value types are
  recorded in the ledger's `values`. `matched` None = an outcome scored nowhere; scoring stays the
  host's, one way for every `Resolved`.
- `ResolverIndex(resolvers)`: one resolver per (route, kind), `ANY_KIND` for every kind on a route;
  two resolvers on one pair (a wildcard over a named kind included) raise `ResolverOverlap`, never
  settled by registration order. `check` refuses the overlap across packs, naming both.
- `resolve_with(index, claim, *, ports, known_by)`: a known route with no rule for the kind is
  `NO_RULE` (`na`); an unknown route stays queued and marks the unit degraded (grades are
  write-once, so a wrong `na` could not be taken back); a resolver that raises stays queued and
  degrades; a None past the resolver's `give_up` beyond the horizon is `na`.
- `check` holds a `ClaimResolver` to its kind (its name is its key; routes are `[a-z0-9_-]` slugs;
  at least one kind, `*` alone; `resolve` callable; `give_up` positive or None) and refuses it from
  a pack pinning `content` below 1.2.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.2. A pack pinning `content = "1.0"` or `"1.1"` still loads.

## [0.6.0]

### Added

- The CONTENT contract 1.1 (a minor: only adds). New kind `content_claim_producer`, a
  `content_data.claims.ClaimProducer(name, voice_prefix, kinds, claims)`: `claims(window, *,
  ports)` returns a `ClaimBatch(rows, drafts, counts)` of `ClaimDraft`s, each carrying its
  `Evidence`. `check` holds it to its kind (its name is its key; its `voice_prefix` is
  dot-separated `[a-z0-9-]` slugs; it declares at least one claim kind; `claims` is callable) and
  refuses it from a pack pinning `content = "1.0"`.
- `content_data.claims.write_claims(producer, batch, write=)`: the one writer every producer's
  drafts go through. Idempotent through the host's store, once per (author, subject, kind, key)
  (`write` returns whether it wrote, so a re-read counts as `dup`); a draft with no evidence or an empty quote, a kind its producer did not
  declare, an author outside the producer's prefix, a naive time, or an empty subject, key,
  statement or horizon is REFUSED, counted as `refused_<reason>`, and marks the host's unit
  degraded (`observe`). Returns a `ClaimRun`, attached to the unit with `observe.note`.
  `voice_id` / `voice_slug`, `Window` (`Window.nightly`, `NIGHTLY_WINDOW` = 14 days),
  `parity_key` / `parity_multiset` (the strangler's parity identity).
- The ledger records the value types a kind hands over under `values` (`VALUES`: `ClaimBatch`,
  `ClaimDraft`, `Evidence`), held by the same shape rule; removing one is a major.

### Changed

- `CONTENT_CONTRACT` / `SPEAKS` are 1.1. A pack pinning `content = "1.0"` still loads.
- Depends on `platform-kit[packs,plugins]` at `platform-kit-v0.6.0` (HEAD's platform-kit, so pip
  and uv install the same sibling code).

## [0.5.0]

### Added

- `content_data.contract`: the CONTENT contract 1.0 (id `content`), a further contract on
  pack-contracts 1.1. `SPEAKS` for `load_packs(contracts=)`, `KINDS`, `check(report)` (every
  `content_*` contribution of a pack report held to its kind; refused by key and pack: an unknown
  `content_*` kind, a contribution with no owning pack, a pack that pins no `content` or a pin
  this host does not satisfy or older than the kind, a wrong type, a `SourceKind` whose name is
  not its key, a relative `PromptPacks.root`), and its own append-only ledger, held by
  `pack_contracts.surface.verify_ledger` with this contract's `evolution_errors`
  (`python -m content_data.contract surface|verify`). 1.0 ships only the kinds with a producer and
  a consumer today: `content_config`, `content_source_kind`, `content_prompt_packs`. No tier in
  the ledger until something reads one. A value kind's surface (`content_data.contract_shape`) is
  its class, `frozen`, and its fields IN ORDER with resolved, qualified annotations, `kw_only` and
  the default's (or factory's) value: a minor may only append defaulted fields.
- The PACK path: `plugins.discover` / `loader.load` / `configs.load_config` take `pack_report=`
  (a `platform_kit.packs` report), held by `contract.check`. A `SourceKind` (now carrying `kind`)
  and the new `PromptPacks` value type arrive under the same checks and duplicate refusal as the
  hooks. `plugins.checked_kind` / `checked_root` are the one check both paths run.
- `Plugins.via_hooks`: every plugin but the core's built-in still registering through the
  deprecated hooks -- the adoption telemetry a host logs at boot.
- `content_data.gate`: absence as a value (`absent`, `is_absent`, `gated`, `absent_prose`,
  `absent_notes`) over `InputGate`, the shape `platform_kit.lanes.gate.SourceGate` already has.

### Deprecated

- The `content_data` hooks `register_sources` / `register_packs`: contribute a `SourceKind` /
  `PromptPacks` instead. No runtime warning yet (it would fail every consumer suite run with
  `-W error` before any host has moved); removed at 1.0.0.

### Changed

- `configs.configs` / `configs.select` take a pack REPORT (held by `contract.check`, so a pack not
  pinning `content` is refused) or a bare mapping of the host's OWN configs; `owner=` is gone (it
  was the path that skipped the pin check). `configs.checked` is the one config check.
  `loader.load` refuses `plugins=` together with `pack_report=`. A value kind's defaults must be
  stable literals; its surface records `eq` and each field's `init`.
- Depends on `platform-kit[packs,plugins]` at `platform-kit-v0.5.2` (`Packs.pins`; brings
  pack-contracts 0.2.1).

## [0.4.0]

The first release from the groundwork workspace (`packages/content-data`). Releases up to 0.3.0
were made from a private repository; only the code moved, not its history.

### Changed

- Released by the tag `content-data-vX.Y.Z`; the distribution name (`content-data`) and the import
  path (`content_data`) are unchanged.
- The plugin entry-point group (and pluggy project name) is `content_data`
  (`registry.hookspecs.PROJECT`).
- `Email.primary_label(label_map)` takes any `Mapping[str, str]` and returns `str`; the fallback is
  the module constant `OTHER` (`"other"`). The fixed label-class `Literal` is gone: the classes are
  the deployment's.
- `requires-python` is `>=3.12` (was `>=3.13`), and platform-kit is named by its release tag
  `platform-kit-v0.4.3`.
- `mail.sources.gmail.run(dataset_name=)` names the dlt dataset (default `DATASET_NAME`).
- Floors: `pyyaml>=6.0.1` (6.0 has no 3.12 wheel), `httplib2>=0.31.1` (the first on pyparsing's
  snake_case API).

### Removed

- Every repository and use case bound to one deployment's tables (the mail, rag and registry
  repositories, the rag store step and its corpus text, the registry mirror). They belong to the
  domain that owns those tables. The `rag` extra went with them; `rag.vectors` needs none.
