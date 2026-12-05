# content-data

A domain-neutral content core for Python: a domain's content sources declared as DATA (one
`content.yaml`), validated against source kinds that are built in or contributed by a pack, with prompt packs pinned by
version and fingerprinted once. A conformance kit lets a domain prove, offline, that every source it
declares can be called stale by something outside it and normalizes its recorded input. It owns no
table, no schedule and no process: the host composes it at its composition root.

> Status: 1.x. A package of the [groundwork](https://github.com/mjdevaccount/groundwork) workspace, released by the tag
> `content-data-vX.Y.Z`. Pin the tag and the subdirectory:
>
> ```toml
> [tool.uv.sources]
> content-data = { git = "https://github.com/mjdevaccount/groundwork", tag = "content-data-v0.6.0", subdirectory = "packages/content-data" }
> ```
>
> content-data names platform-kit, so a uv consumer that also names platform-kit (or
> pack-contracts) pins it at the SAME tag (workspace README, "Consuming several packages").

## The pieces

| module | what it is | extra |
|---|---|---|
| `registry.model` | the `content.yaml` model: `SourceBase` (a domain subclasses it), `Rights`, `Cadence`, `Freshness`; `build(kinds, base=)` returns the model over the registered kinds, one discriminated union on `kind:`, `extra="forbid"` all the way down | — |
| `registry.loader` | `load(path, base=, spec=, builtins=, pack_report=)`: collect the kinds, validate, resolve every pack ref, build one lane spec per source; EVERY defect raises `ContentRegistryError`, all of them at once | — |
| `registry.plugins`, `registry.kinds` | collect the kinds and prompt-pack roots from built-ins (`discover(builtins=[(name, contributions)])`, each a `SourceKind` or `PromptPacks`) and the pack path (`discover(pack_report=)`); the built-in kinds and their offline normalizers. Nothing is discovered: no entry-point group is read | — |
| `registry.packs` | a prompt pack as one artifact with one identity, `pack_sha` (sha256 over the pack's file bytes in a fixed order); an `agent.yaml` snapshot and output schema drift-checked at load | `evals` (grader dataset, AgentSpec) |
| `registry.configs` | a pack-contributed `content_config` (platform-kit's pack loader) as the loader's arguments | — |
| `contract` | the CONTENT contract: its id, `CONTENT_CONTRACT`, `SPEAKS` (what a host passes the pack loader), `KINDS`, `check()`, and its own append-only ledger (`python -m content_data.contract surface\|verify`) | — |
| `claims` | the claim WRITER (contract 1.1): `ClaimProducer` (kind `content_claim_producer`), `ClaimBatch` / `ClaimDraft` / `Evidence`, `write_claims(producer, batch, write=)` (idempotent, refusals counted by reason and the unit marked degraded; 1.6: declared `abstains` split out as `ClaimRun.abstained`, an undeclared one degrades the run), `valid_abstain`, `voice_id`, `Window.nightly`, `parity_multiset` | — |
| `resolvers` | the claim RESOLVER (contract 1.2): `ClaimResolver` (kind `content_claim_resolver`, one per (route, kind), `ANY_KIND`, `give_up`), `DueClaim` / `Resolved`, `ResolverIndex` (overlaps refused), `resolve_with(index, claim, ports=, known_by=)`: a known route with no rule is `na`, an unknown route or a raise stays queued and degrades the unit | — |
| `entities` | the entity RESOLVER (contract 1.3): `EntityResolver` (kind `content_entity_resolver`, one per axis, its refusal `reasons` declared), `Entity` / `Refused`, `EntityIndex` (overlaps refused), `resolve_entity(index, axis, mention, context=, as_of=)` (a raise, an undeclared reason or a bad answer is a counted refusal and degrades the unit), `tally`, `parity` (a blind pair is never equal) | — |
| `golden` | the golden hand-off (contract 1.4): `Golden(output, prepare=None, extra=None, role=None)` per prompt pack, carried on `PromptPacks.golden`; `golden_index(contributions)` joins them into one pack id -> Golden map (a pack id claimed twice raises `GoldenOverlap`), `golden_errors` | — |
| `market` | work-market producers (contract 1.5): `MarketActions(name, module)` (kind `content_market_actions`, `module` a pluggy plugin with a `market_actions()` hook), `market_builtins(found)` -> `(name, module)` pairs for llm-ports `load_packs(builtins=)` (one module twice raises `MarketOverlap`), `market_errors` | — |
| `loops` | learning loops (contract 1.7): `LoopSpec` (kind `content_learning_loop`, five stage `Slot`s, status rules checked at construction, `window_h(session_floor_h=)`, `probed`, `missing`, `claimed_tables`), `Slot` (`countable`, `work_name`, `on_demand`), `STAGES` / `STATUSES` / `PROBED_STATUSES`, `loop_errors` | — |
| `publishers` | publishers as data (contract 1.8): `Publisher(name, voice_prefix, prompt_root, prompt_overrides, branding, source_binding=None)` (kind `content_publisher`), `publisher_errors`, `publisher_errors_across` (a prompt root or override that does not resolve, two colliding voice prefixes, a binding to an undeclared source kind), `owner_of(publishers, voice)` | — |
| `probes` | a pack's absence detectors as data (contract 1.9): kind `content_probe` is a `platform_kit.watch.spec.WatchdogSpec` (re-exported with `Probe`, `Status`); `probe_errors` (an id that is not a kebab-case slug, no description, no callable probe). The owner and `watches` kinds are the host's vocabulary, held by its `WatchRegistry` | — |
| `gate` | absence, the third state: `absent(reason)`, `is_absent`, `gated(gate, session, id, read)`, `absent_prose`, `absent_notes` over an `InputGate` (platform-kit's `SourceGate` conforms) | — |
| `registry.schema` | `content.schema.json` rendered from the same model the boot validates with | — |
| `conformance` / `testing` | the kit a domain's CI runs over its own registry and SYNTHETIC fixtures; `FakeRuns`, `unbound()` | — |
| `ports` | the `RunLedger` port and the once-per-process binding (`bind`, `ports`; unbound RAISES) | — |
| `observe` | the report hook: the host installs a sink, the core reports `degraded(reason)` and `note(**attrs)` | — |
| `mail.domain`, `mail.sources` | the `Email` row; a Gmail dlt source with a per-message SKIP / RETRY / FAIL policy | `gmail` |
| `sources.telegram` | a public Telegram channel read over MTProto (Telethon `StringSession`, never a login): `fetch_since(api_id=, api_hash=, session=, channel=, min_id=, since=, limit=)` -> `ChannelMessage`s oldest first; a session Telegram no longer honours (empty credential, unauthorised on connect, the 401 / 406 family mid-read) RAISES `TelegramNotAuthorized`, never an empty list; text-less posts are counted (`observe.note`); `read_channel(client, ...)` over any `ChannelClient` | `telegram` |
| `research.domain`, `research.repositories` | a web-research service's local stores: `StorePaths` (one data directory, fixed file names); the SQLite repositories `LedgerRepo` (every metered call, the query hashed never stored, a Prometheus view that emits `research_ledger_up 0` and nothing else when unreadable), `FetchCacheRepo`, `KnowledgeRepo`, `MemoryRepo`, `SignalsFtsRepo` (an FTS5 shadow of a read-only signal store); the pure domain: `chunking` (table-aware page chunks, budgeted pick in document order), `lanes` (a SearXNG category/engine the running instance has, anything else refused), `policy` (fetch refusals, source authority), `text` (cache key, FTS5 MATCH builder). Every store is FAIL-OPEN: a store that cannot open degrades, never raises | `research` |
| `research.usecases` | the research mechanism behind ports (`SearchProvider`, `Rerank`, `Ledger`, page fetchers): `Search` (lanes, recency window, rerank, dedup, one ledger row per call), `SearchText`, `Fetcher` (SSRF refusal, cache and fetch tiers), `Evidence` (dated spans, no model), `Knowledge`, `MemoryRecall`, `SignalsSearch`, `Inflight`, `Quotes`, `readiness`, `rerank_meter`. The clock (`today=`) and the parked-engine table (`parked=`) are the consumer's, injected | `research` |
| `research.mcp` | a research middleware's model-free routes as one remote MCP endpoint: `domain.identity` (fail-closed `build_config`, `caller_for` -- the ledger caller is the verified identity, never a tool argument -- `allowed_hosts`, `query_hash`), `usecases.relay` (`Relay`: at most N calls upstream, a busy refusal, one `tool_call` log line per call that never carries the query), `usecases.readiness` (bearer hop AND key set), `routers.guard` (`AccessGuard`: 403 without a verified proxy assertion; /healthz and /readyz open for GET), `routers.tools` (`build_server`: `search`, `reddit`, `evidence`), `routers.app` (`build_app`: stateless JSON /mcp, Host/Origin allow-lists, the probes, a lifespan `background` coroutine). The name, instructions, verifier, upstream adapter and heartbeat are the consumer's | `research` |
| `rag.corpus` | retrieval corpora as data (contract 1.11): `RagCorpus(name, sources, label, space=None)` (kind `content_rag_corpus`: the store source tags a corpus owns), `corpus_errors`, `corpus_errors_across` (one tag claimed by two corpora), `sources_of(corpora, *names)` (an unknown name raises), `owner_of_source` | — |
| `filters` | item quality as data (contract 1.12): `ItemFilter(name, sources, reasons=(), refuse=None, clean=None)` (kind `content_item_filter`), `filter_errors`, `apply(item, raw, filters) -> FilterVerdict` (cleans, then refusals; an undeclared reason is an error); the conformance kit takes `filters=` | — |
| `items` | a pack's read of its stored items (contract 1.13): `ItemReader(name, sources, items)` (kind `content_item_reader`) returning `ItemRow(item_id, received_at, title)`s newest first; `reader_errors`, `reader_errors_across` (one source, one reader), `reader_for`, `sources_read` | — |
| `rag.vectors` | an ok embed result as vectors (`EmbedError` otherwise) and pgvector's input literal | — |
| `repositories.base` | `SqlRepository`: one session-bound base with four execute shapes | `db` |

## The content contract

One contract every content pack follows, however deep it goes. A content pack is a
[pack-contracts](../pack-contracts) pack that pins it in its manifest:

```toml
contract = "1.1"        # pack-contracts 1.1: the `contracts` map
[provides]
content_source_kind = ["meter"]
[contracts]
content = "1.0"         # at least 1.0, below 2.0
```

The host speaks it, and holds what the packs contributed to its kinds:

```python
report = load_packs(pin=pin, contracts=SPEAKS)
found = check(report)  # every content_* contribution, held to its kind and its pack's pin
registry = loader.load(path, base=..., spec=..., pack_report=report)  # runs check() itself
```

A pack's DEPTH is the set of kinds it provides; the contract forces no pack to provide any. 1.0
shipped only the three kinds that had a producer and a consumer -- `content_config`,
`content_source_kind` (a `SourceKind`) and `content_prompt_packs` (a `PromptPacks` root). A
further kind enters in the MINOR whose adoption step first uses it: 1.1 adds
`content_claim_producer` (a `claims.ClaimProducer`), and records the value types it hands over
(`ClaimBatch`, `ClaimDraft`, `Evidence`) in the ledger's `values` under the same shape rule; 1.2 adds
`content_claim_resolver` (a `resolvers.ClaimResolver`, handed a `DueClaim`, returning a `Resolved`); 1.3 adds
`content_entity_resolver` (an `entities.EntityResolver`, returning an `Entity` or a `Refused`); 1.4 adds `PromptPacks.golden`
(the golden harness's hand-off per prompt pack, a defaulted field, so no new kind); 1.5 adds `content_market_actions`
(a `market.MarketActions`: a pack's work-market producers); 1.6 adds `ClaimProducer.abstains`
(the declared abstention names, a defaulted field, so no new kind); 1.7 adds `content_learning_loop`
(a `loops.LoopSpec` of `loops.Slot`s: one learning loop declared as data); 1.8 adds `content_publisher`
(a `publishers.Publisher`: who a pack publishes as, bound to its voice prefix, prompt root and branding); 1.9 adds `content_probe`
(a `platform_kit.watch.spec.WatchdogSpec`, re-exported by `probes`: one absence detector the pack owns, registered in the host's watch registry beside its own); 1.10 makes that spec a pack contribution (a field, no new kind); 1.11 adds `content_rag_corpus`
(a `rag.corpus.RagCorpus`: the store source tags a pack's retrieval corpus owns; one tag claimed twice is refused); 1.12 adds `content_item_filter` (a `filters.ItemFilter`: an item-quality rule over named sources, refusals from a declared set); 1.13 adds `content_item_reader` (an `items.ItemReader`: the read of a pack's stored items over the sources it names; one source claimed by two readers is refused). A pack that contributes a
`content_*` kind must pin `content` in its manifest (`check` refuses it otherwise, and refuses a pin
older than the kind). A minor only adds (a kind whose `since` is that minor, a defaulted field
APPENDED to a value type); anything else -- a class swapped, a field moved, re-typed or
re-defaulted, a Protocol member changed -- is a major, and the ledger (`contract-ledger.json`, held
by pack-contracts' one rule) refuses it. The `content_data` hooks (`register_sources`,
`register_packs`) went at 1.0.0: a host hands its own kinds and roots in as `builtins`, and code
from another distribution arrives as a pack.

## Rules it keeps

- **Everything domain-shaped is an argument**: the source model, the lane spec, the built-ins,
  the embedder, the dlt destination, the `RunLedger`, the report sink.
- **The core is light**: an extra's library is imported at module scope only by that extra's
  modules (an import-linter contract in the workspace `pyproject.toml`).
- **Fixtures are SYNTHETIC.** The conformance kit refuses a fixture that is not marked so.
