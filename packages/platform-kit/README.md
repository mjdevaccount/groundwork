# platform-kit

The service platform a family of Python services shares: typed config, one push path, a watchdog
plane, a duplicate-guarded registry, a strict plugin loader, a FastAPI composition root, canonical
fingerprints, a Postgres rate budget, declared ingest lanes with a freshness verdict, a daemon run-loop kit (a gated loop, a heartbeat
file, a bounded write retry), and shipped Windmill step templates. One subpackage per plane.

Every consumer fact is an argument. The package names no table, environment variable, host,
schedule or vocabulary of its own: the state table, the owner list, the push transport, the env
names and the market gate are all passed in. `tests/test_purity.py` holds the package to that, and
to its declared imports. The one exception is the notify CLI's file lookup: a policy path, else
`$PLATFORM_KIT_NOTIFY_POLICY`, and a sender-registry path, else `$PLATFORM_KIT_NOTIFY_PUBLISHERS`
(the package ships neither file; neither given is exit 2, never a default).

Python 3.11 or newer. On 3.11 every extra installs except `sql` and `packs`: those name the
first-party `primitives-kit` and `pack-contracts`, which require 3.12. CI runs the suite on 3.11
(`py311`) as well as 3.12-3.14.

## The planes

| module | what it is | extra |
|---|---|---|
| `registry` | `Registry`, the "specs declared at import, keyed by id" table: a duplicate id raises (or an equal re-import returns the one held), `freeze()` after boot | none |
| `stamp` | canonical JSON fingerprints, pinned bit-for-bit (a persisted stamp never changes algorithm) | none |
| `sqlkit` | `qualified()` for a consumer-supplied `schema.table`, `savepoint()` per fan-out member, `json_text()` for a jsonb bind, `is_contention()` / `is_wire_desync()`, the two error classes a new attempt can clear; `worklist_check()`, the verdict on one pass over a horizon work-list (JAMMED: a full scan graded nothing; FILLING: residue at half the cap), logged at its tier and handed to a `note` hook healthy included; `json_value()` (a jsonb value read back as text decoded), `jsonable()` (JSON-native python for a response body, nothing else touched) | none |
| `sqlkit.probe` | health probes that never join the contention they measure: `arm_lock_ceiling()` (`SET LOCAL lock_timeout`, armed once outside per-probe savepoints), `SinkCheck` + `latest_row_ages()` (each sink's newest row and age in one statement, every read bounded to a window so partitions prune; none in the window = None) | `sql` |
| `sqlkit.migrations` | a numbered-SQL migration tree held to account against the database it built: `ledger` (files vs ledger rows, sha256 of the BYTES: applied / unverifiable / edited / pending / orphan, a verdict, a `Probe` and a CLI report; a `contract_from` line turns a rowless file from a record into an outage), `rollback` (`Rollback`: a `-- ROLLBACK-BEGIN/END` block run and the ledger row deleted plus a `rollback` event in ONE transaction, refused unless the version is the live max and the caller's `check` accepts every statement; `rollback_statements()` the one block parser), `catalog` (`CatalogDrift`: the live catalog vs a replay's snapshot through an allowlist whose every entry says why), `policies` (background retention/compression policies the files declare, replayed in order, vs the ones running: missing / stale declaration / extra). Tables, directory, schemas, hints and watch ids are the caller's | none |
| `sqlkit.migrations.ledger_store`, `.catalog_store` | `LedgerStore` over the consumer's ledger and events tables (the hash columns probed, not assumed), with `ddl()`; `catalog_lines()`, one `kind\|fqn\|detail` line per object a migration can change (Postgres alone, or with the TimescaleDB kinds), `live_policies()`, `hypertables()` | `sql` |
| `sqlkit.column_watch` | a column that has never been non-NULL is a producer nobody wrote: `run(session, ColumnWatch, Io)` asks every watched table which value columns carry rows but no value in the window, then the same once per declared producer; the allow list, the not-written-by-construction declarations and the closed producer eras each EXPIRE into a finding; `verdict()` is the pure DOWN / INSUFFICIENT / OK ladder, its sentences a `Wording` the caller may replace; `scope` (`ScopeRules`, `classify_scope()`): every table carrying rows is watched, excused with a reason, backlogged or UNDECIDED, and a stale backlog entry is a finding | none |
| `sqlkit.column_watch.reads` | `Reads`, the SQL `Io`: the row floor as `count(*)` over a `LIMIT`, one `EXISTS` per column, the undeclared-producer and reopened-era reads; table names validated, values bound; `scope_probe()`, the live scope verdict over the catalog (unreadable = None counts) | `sql` |
| `io` | `check_size()` / `read_member()`: a body and a zip member bounded (a member's declared size refused, its inflation stopped); `append_daily()`: one JSON line in a UTC-day file, a filesystem error logged and returned as False, never raised | none |
| `hostops.fence` | a box operations API's server-side change fence: `read_mode()` (off / observe / enforce, fails closed), `decide()` against an injected evaluator (423 closed, 503 blind, a reason crosses), `Recorder` (audit line, counters through `textfile`, a push that never carries the command) | none |
| `textfile` | node_exporter textfile metrics: `write()` (atomic, 0644, LF only, refuses a malformed file the collector would drop whole, and a family another `*.prom` in the directory declares differently, with `peers=` for a family split across files; an unreadable directory is an OSError), `malformed()` / `parse()` / `families()` / `escape_label()`, and `put()`: a write proven SERVED by asking the exporter, rolled back when it is not (rc 0 served, 1 refused, 2 could not look, 3 unproven) | none |
| `notify` | `Notifier.notify(Notice) -> Delivery`: dedup, budget, publish, record, never raises; `LocalLedger` holds the same rules in memory when the ledger is down | none |
| `notify.ledger` | `SqlLedger` over the consumer's three tables, with `ddl()` and `outcome_series()` | `sql` |
| `notify.policy` | `NtfyPolicy`, THE reader of a push-quota policy file: validation, `decide()` (cap, night defer, reserve), the send-ledger path, `sent_today()`, the sha256 pin a shared cases file holds, `shell_lines()` for a shell library | none |
| `notify.spool` | the spool file contract a push lands in when it does not post now (night spool, undelivered spool, digest line, send ledger), `read_msg()` its reference reader, `header_safe()` | none |
| `notify.ntfy` | `NtfyTransport`, the pipeline's `Transport` over an ntfy server: tiers through the policy, night defer, cap and reserve holds to the digest, a network-down push spooled for a drain, every request counted, its own degraded paths in `render_lines()` | `http` |
| `notify.publishers` | `Sender`, the declared sender registry, checked against the policy's exemptions | none |
| `notify.alertmanager` | `am_night_findings()`: an Alertmanager config's night mute vs the policy's night, minute by minute, with synthetic alerts routed through the tree | `alertmanager` |
| `notify.cli` | `platform-kit-notify shell\|rows\|check-pin\|check-copy\|am-night\|senders` (also `python -m platform_kit.notify.cli`): 0 clean, 1 findings, 2 blind | none (`am-night`: `alertmanager`) |
| `watch` | `WatchRegistry`, `WatchRunner` (probe per savepoint, transition dedup, re-alert, a never-raising pager), `notify_pager`; `registrants.discover()` / `load()`, the registry populated from the modules whose source registers (none found raises) | none |
| `watch.worklist` | `judge(counts, unhealthy, window=)`: a window of `sqlkit.worklist_*` verdicts as one `Probe` (jammed DOWN, filling WARN, silence INSUFFICIENT, else OK) | none |
| `watch.surfaces` | the three-column table as data: `Surface` (what fails silently, where it lands, who watches it), `attach()` (watcher layers + kind-wide + the rows a row feeds), `unwatched()`, `unwatched_by_kind()`, `stale_keys()`, `in_pool()`, `bad_refs()` (a watcher naming nothing in its pool); rows are the consumer's to derive | none |
| `watch.state` | `WatchdogStateStore` over the consumer's state table, with `ddl()`; `uncovered_failures()`, the failing triggers no follow-up job in the caller's job table covers | `sql` |
| `budget` | `PgWindowBudget`: one fixed-window rate budget per vendor account, shared through a Postgres row; its errors are [primitives-kit](../primitives-kit)'s budget tree | `sql` |
| `config` | `Domain` + `knob()`: every knob has a class (secret, topology, tunable, policy, operational, sealed), a source and a fingerprint; `load_all()` at the composition root; `python -m platform_kit.config lint\|schema\|catalog` | `config` |
| `config.overrides` | the runtime side of config: `ledger` (who moved an OPERATIONAL value and why, `LedgerSpec` naming every table and setting, `judge()` the attribution watch, `listing()`), `view` (every knob's effective value and source, `judge_drift()` against declared overrides), `graded` (the config stamp on graded rows, `judge_unstamped()`) | `config` |
| `config.overrides.store` | `OverrideLedgerStore`, `ConfigVersionStore`, `FlagStore` over the consumer's tables, with `ledger_ddl()` / `versions_ddl()` / `flags_ddl()` | `config`, `sql` |
| `service` | the FastAPI composition root: `Database`, `PgIdentity`, `build_lifespan()`, `ServiceSettings`, typed env-flag families, the `fresh` envelope, one error body, an API-key guard, `/healthz` + `/readyz`, an admin-run timeline, `route_paths` (a router's served prefix composed from source, stdlib `ast`, refusing what it cannot place), `MaintenanceShed` (503 the run prefix while a caller-read flag is armed; an unreadable flag fails open and is counted) | `service` |
| `service.serve` | an ASGI app awaited on the CALLER's loop: `build_server()` (uvicorn with its signal capture off, the caller's term guard the one owner), `serve_until_cancelled()` (a cancel becomes the graceful drain, then re-raises; never started = exit 3), `StopBudget` (the graceful wait held under the container's stop grace, as knobs) | `service` |
| `service.auth` | identity and permission: `Principal` / `Role` / `Permission`, one authenticator per credential type (`ApiKeyAuthenticator`, `JwtAuthenticator`), route-declared policy (`requires()`, `install()` in shadow or enforce, a denial ledger), the shadow-to-enforce readiness check, anonymous reads counted per surface and a redacted posture for an unauthenticated reader; the API-key guard (`ApiKeyGuard`) | `service` |
| `service.auth.jwks` | `JwksVerifier`: an identity-proxy JWT verified against the issuer's published keys (the key set cached for a TTL; a failed fetch is `probe()`'s reason); `cloudflare_access()`, one vendor as an adapter | `auth` |
| `service.auth.users` | user administration over a sign-in directory and a role table: the joined view, add / set role / remove, refusing the last owner and the actor's own sign-in | `service` |
| `service.auth.directory` | `AccessPolicyDirectory`: the sign-in directory over one identity-proxy allow-policy (read-modify-write, an empty list refused, every request counted) | `service`, `auth` |
| `service.auth.store` | `AuthStore` over the consumer's denial, role and observation tables, `ddl()` | `service`, `sql` |
| `service.auth.key_usage` | `KeyUsageStore` and `flush_once()`: the in-process key-usage view folded into the consumer's ledger table | `service`, `sql` |
| `plugins` | `load()` / `collect()`: pluggy as the transport, `Registry` as the store; a plugin that fails to load stops the process | `plugins` |
| `packs` | `load_packs()` / `survey()`: the ONE path from an installed [pack-contracts](../pack-contracts) pack to its contributions (manifests read without import, a `<PREFIX>_LOAD_PACKS` allow-list, the merge, the import through `plugins`, the key check); every pack's state in one report; `python -m platform_kit.packs list` | `packs` |
| `lanes` | `LaneSpec` (a lane's tables, freshness column, cadence, schedules, clock), `LaneVocab` (the consumer's estate names: an empty list refuses every reference) and `LaneRegistry` (checked on registration; `blast_radius()`, `sources_of_table()`) | none |
| `lanes.freshness` | `judge(spec, Observation, now=)`: the output-age verdict over a closed state list, counted on the lane's own `Clock` (a protocol; `register_clock()`, the built-in `WALL`); a clock that cannot count is `unknown`; `run_arm()`, fresh output without the lane's own finished run inside the limit is STOPPED | none |
| `lanes.gate` | `SourceGate`: switched off, or input absent, from two injected reads; an unreadable switch fails open loudly and rolls the caller's session back | none |
| `lanes.land` | `land_and_promote()`: a dlt resource landed raw and promoted by its load id in one transaction, schema contract explicit, zero rows raised, an opt-in heartbeat row | `dlt` |
| `lanes.destination` | `nolock_postgres()`: dlt's postgres destination with staging TRUNCATE swapped for DELETE | `dlt` |
| `daemon.heartbeat` | `HeartbeatFile`: the liveness file a healthcheck reads (throttled `beat()`, an async `start_task()` ticker whose write runs off the event loop, `abeat()`, slow writes counted and logged, never raises, an injected per-write hook for a scraped gauge, failures counted); `age_s()` and `python -m platform_kit.daemon.heartbeat PATH MAX_AGE_S`, 0 fresh, 1 stale, 2 absent | none |
| `daemon.requeue` | `requeue_failed()`: a failed write batch put back ahead of newer rows, bounded, the oldest dropped first and counted | none |
| `daemon.lock` | `single_daemon_lock(connect, name)`: one process per role, a session advisory lock held for the process's life on the caller's direct connection (`LockHeld` names the holder; a ping that fails or goes silent cancels the body as `LockLost`), `lock_key()`, `HOLDERS_SQL` for an observer | none |
| `daemon.gauges` | `Gauge` / `Total` (a point-in-time value set over its row, a counter's running total added to it; each refuses the other's name), `LabelCounter` (a closed label set; an `other=` bucket for values the caller does not choose, `totals()` every pair zeros included), `Increments` (running total -> increment, reserved and given back on a failed write, so a restart is an increase a reader sees), `shape_error()` / `split_renderable()` | none |
| `daemon.build_clock` | `BuildClock`: an on-demand build's cost by phase, its outcome counter, a last-attempt-failed STATE a rule reads and an OWNED in-flight clock (a hung build shows only there), as exposition lines; absent until something happened | none |
| `daemon.gauge_store` | The gauge store's statements for a caller-named `schema.table`, rendered in `named` or `pyformat` binds from one template (upsert, the counter ADD with a NULL keeping the other side, retire, prune older than, read all, `SET LOCAL` timeouts); `GaugeStore` / `AsyncGaugeStore` over the caller's executor, a sync `(sql, params) -> rows` callable or an async one; `ddl(table)`. No driver imported | none |
| `daemon.gauge_publish` | `GaugePublisher`: one process's writes into that store -- a counter lands as the increment since its last landed write (given back when the write does not commit), every series it wrote is re-vouched at least every `vouch_s` so a quiet one never ages into the prune, a retirement deletes a moved series in the same transaction, one unrenderable series costs only itself; `publish()` writes from an event loop or a plain thread and never raises; `read_render()` renders every row and an unreadable or slow table as ONE counted error, never as nothing to report; `prune()` deletes the unvouched and the unrenderable in one transaction and answers None, never 0, when it could not run; `PublishHooks` (refused, failed once per streak, recovered, retired, unreadable, prune_failed). `daemon.gauges.render_rows()` is the text exposition, with a derived per-daemon age and every unrenderable row counted | none |
| `daemon.gauge_session` | The store and the publisher over an async SQLAlchemy session: `session_execute`, `SessionTxn`, `session_store`, `session_unit` | `sql` |
| `daemon.cadence` | `every()`: the async cadence loop (a callable interval re-read each round, a raising body logged with its stack and the rhythm kept, `Next.AGAIN` / `Next.STOP`, `sleep_first`); `coalesced()`: the wake-driven loop (a burst of wakes is one run, a wake during a run kept for the next); `WakeFanout`: per-key wake events, one per consumer loop; `EventLog` | none |
| `daemon.producers` | `SharedProducers`: a compute-once cache of live values, one background task per key shared by every reader, a first read that waits for the first build, idle producers retiring themselves; `stats()` counts running producers, raising builds and None builds | none |
| `daemon.loop_lag` | `LoopLagMonitor`: an event-loop lag sampler (sleep drift: last lag, a rolling maximum, stalls and stalled seconds counted) and a watcher thread that captures the loop thread's stack and the tracked work in flight WHILE the loop is held, handed to `on_stall`; `LagSnapshot.gauges(prefix)` as `daemon.gauges` readings (None before the first sample, never 0); `LagTrackingMiddleware`, a pure ASGI middleware that tracks every request | none |
| `daemon.wake` | `pg_listen_forever()` / `nats_wake_forever()`: a LISTEN or a NATS subscription held for process life whose only job is to wake something; a keepalive that detects a half-open link, reconnect on any error, the connection closed on every exit, `on_state` for a gauge; the connection factory is the caller's | `daemon` |
| `daemon.publish` | `ThreadedPublisher`: a best-effort side publisher for a sync, latency-sensitive caller -- its own loop on a daemon thread, a bounded queue, `publish(subject, payload)` never blocks or raises, every copy that misses the wire counted in `dropped` (`stats()`); reconnect on any error; the connection factory is the caller's and `None` is the disabled no-op | `daemon` |
| `daemon.loop` | `run_forever()`: a work loop behind an injected open/closed gate, capped exponential backoff, a failure ceiling that raises the last failure; `beat` is a required argument | `daemon` |
| `daemon.contention` | `retry_contention()`: a bounded full-jitter retry of a write on the contention SQLSTATEs and the wire desync only, `on_retry` / `on_giveup` hooks, the original error re-raised | `daemon` |
| `jobs` | the job-engine port: `ScheduleSpec`, `LiveSchedule`, `Runnable` (a deployed script or flow and its declared inputs), `Run` (a closed state list), `EngineBlind` (a named reason), and the `Engine` protocol (`schedules()`, `schedule(path)`, `runnables()`, `runnable(path, is_flow=)`, `runs(since=, schedule=, runnable=)`, `result()`, `version()`); the write half: `WriteIntent` (verb, target, `at`, value digest, never the value) and the `AuditSink` protocol (`before` refuses = no write, `after` records the outcome) | none |
| `jobs.judge` | pure verdicts: `drift(declared, live)` (missing, extra, changed per field; unknown args are no difference), `silent(live, now, grace=)` (an enabled schedule with no queued firing or one overdue, read from the queue, never a cron parser), `prom_lines()` (the verdict as a textfile, with a checked-timestamp series for an outside staleness rule), `latest(runs, n=)` (each schedule's latest runs; a skip is not a run), `failing(runs, is_managed_skip=)` (a schedule whose latest two runs both failed, or whose only run did; the managed-skip predicate is the caller's and is asked only about a run already found failing) | none |
| `jobs.queue` | a Postgres job queue on ONE table that is the queue, the progress store and the result store (a SKIP LOCKED poll, no LISTEN/NOTIFY: works behind a transaction-pooling proxy): `KindRegistry` (kind -> handler, strict), `JobCanceled`, `JobEnqueueFailed`, `parse_lane()`, and `Hooks`, the caller's telemetry injected (a `Unit` per run, the current unit, failure and degraded marks, the trace id, a structured logger) | none |
| `jobs.queue.heartbeat` | `Heartbeat`, a liveness beat on its own OS thread (a CPU-bound handler cannot starve it), behind a `Writer` protocol; `DbapiWriter` over any autocommit `pyformat` DB-API connection factory; `MemoryWatch` (the peak rides the beat; `job_memory_pressure` on the rising edge) | none |
| `jobs.queue.store` | `JobStore`, every statement on the consumer's job table (enqueue; three doors into `running`, each honouring the claim gate inside its own statement; progress that returns the cancel flag; finalize; the stall reaper), `GateStore` (the gate and the backlog behind it), `ddl()` | `sql` |
| `jobs.queue.journal` | `StepJournal`: the completed steps a retry skips (a raised step is unrecorded; the skip is a whitelist of states; unreadable fails open and marks the run degraded) | `sql` |
| `jobs.queue.client` | `JobQueue`: `enqueue()` raises when nothing was recorded; `report()` / `checkpoint()` (progress is the cancel check, with the ETA) never raise; finalizers; retry-safe kinds; `PhaseClock`, per-phase totals | `sql` |
| `jobs.queue.worker` | `Worker`: the serial claim-run-finalize loop (one unit per job, queue wait, execution trace, threaded heartbeat with an event-loop fallback, the stall reaper at start and while idle) | `sql` |
| `jobs.queue.background` | `BackgroundRuns.accept()`: open a row straight as running, answer the id at once, run in this process; single-flight per kind (`OtherRunOpen`), a held gate refuses (`GateHeld`); `Progress` from the loop or a thread | `sql` |
| `jobs.queue.eta` | the per-step ETA model (`build_model`, `eta_seconds`: None, never zero, when it cannot say), `EtaTracker` (prime, observe, settle, the realized error noted at a successful finish) and `judge()`, the verdict on published ETAs | none |
| `jobs.queue.gate` | `summarize()` the claim gate (ok / maintenance / warn: a lease that lapsed without a release) and `plane()`, never raising | none |
| `jobs.queue.hold` | `apply_held()` / `apply_catching_up()`: a held consumer, or one demonstrably draining after a hold, reads as maintenance and never as a stalled queue (dead letters always refuse) | none |
| `queue.pgmq` | pgmq on the caller's session, nothing committed (the transactional outbox): `PgmqQueue` (send, delayed send, read, delete, archive, set_vt, depth; every overloaded bind cast), `queue_metrics()` (every queue from `pgmq.metrics_all()` in one read, plus a recent dead-letter count from a counter function the caller names; None when none is named), `QueueMetrics`, `queue_status()` (ok / warn / down against `QueueThresholds`), `dead_letter_ddl()` (that counter, optionally `SECURITY DEFINER`). Queue names are arguments | `sql` |
| `windmill` | shipped Windmill step templates (`post_admin_run`): `names()`, `render()`, `copy()`; `python -m platform_kit.windmill list\|copy\|version\|schedules\|schedule\|runnables\|runnable\|runs\|result\|silent\|drift\|sql\|sql-check\|push-plan\|diff-signs`: 0 clean, 1 findings, 2 blind | none (`drift`: `windmill`) |
| `windmill.admin_job` | one scheduled admin-run job declared once: `build()` (the ONE reading of the keywords: the `AdminRuns.declare` spec + an `AdminJob` with its `Beat`s), `render_flow(job, target)` (one step on the shipped `post_admin_run`, the shed retry, the failure handler, input defaults baked in) and `render_beat()` (its schedule, `no_flow_overlap` from the cron); `Target` = service URL, key variable, handler, timezone, owner email | `windmill` |
| `windmill.client` | `WindmillEngine`: the `Engine` port over Windmill's REST API on `urllib` (runs from a bare source checkout), the token read per request from an injected source, every failure one `EngineBlind` reason, bounded retries on 429/502/503/504, paging with a cap; `variable(path)`, Windmill's own read outside the port | none |
| `windmill.sql` | the ONE text of the Windmill v2 job queries (`failures`, `latest`, `schedules_last_run`, `stale_failures`, `schedule_enabled`), each one tagged line; `check()` proves a vendored copy (dashboard, exporter yaml) is verbatim and pins the untagged values beside it | none (YAML files: `windmill`) |
| `windmill.push_plan` | `parse()` / `classify()`: a `wmill sync push` dry-run plan item by item (`change`, `file`, or a live-only `flow`/`script`/`schedule`/`trigger`, a gone item's files folded into one row); `diff_signs()`: `--show-diffs` colour as `+`/`-`; a plan that is not the CLI's result is refused | none |
| `windmill.shed` | `SHED_RETRY`: the one step retry that outlasts a planned-maintenance shed (31 min, gated on `SHED_STATUS` and the step's own `ConnectError` only); `delays_s()` / `window_s()`, Windmill's delay arithmetic over any declared retry | none |
| `windmill.cron` | `min_gap_s()`: a six-field cron's shortest gap over a week; `needs_no_overlap()`: the cadence is inside the retry window | `windmill` |
| `windmill.tree` | `read_tree()`: the declared schedules of a `wmill sync` tree; an absent or empty tree is refused, never read as "nothing declared" | `windmill` |
| `windmill.write` | `WindmillWriter`: audited writes (`set_variable`), each `AuditSink.before` -> request -> `after`, on the reader's transport; a writer cannot be built without a sink | none |
| `otel.tracing` | `setup()`: the process's tracer provider (idempotent, fail-open, dormant without `OTEL_EXPORTER_OTLP_ENDPOINT`), outbound-HTTP spans; `trace_engine()` (statement spans on one SQLAlchemy engine, `False` and a warning when the instrumentor refuses it; the verdict kept, `statement_span_lines()` renders it 1/0, absent before), `instrument_app()`, `unit_span()` for work no request wraps, `record_failure()` for a span whose code catches its own exception | `otel` |
| `otel.sampling` | `BoundedTraceSampler`: a per-trace child-span budget around the environment's sampler (roots never dropped, one warning per capped trace); `span_cap()` parses the caller's setting | `otel` |
| `otel.logs` | `add_trace_context` (structlog processor: `trace_id` / `span_id` at W3C widths), `current_trace_id()` / `current_span_id()` (None outside a span), `configure()`: structlog and the stdlib root handler as one JSON chain, exception frames without locals | `otel` |
| `http` | `RequestCounter` (requests per client label and outcome, rendered as Prometheus text lines; the metric name is the consumer's), `async_client()` / `sync_client()` (an httpx client whose transport counts), `counted_transport()`, `bearer()` | `http` |
| `http.image` | `check_url()` / `fetch()`: an image URL the service did not write, refused by address class (every resolved address global), redirects followed and re-checked hop by hop, the body streamed under a byte cap; every refusal one WARNING and a count in `REFUSED` | `http` |
| `testing.imports` | `walk_modules`, `loaded_vendors`: import a package's modules in a fresh interpreter and name the extra-only vendors that loaded | — |
| `testing.plugin_conformance` | `PluginConformance`, the mixin a plugin loader runs to prove it keeps the loader contract | `plugins` |
| `testing.jobs` | `FakeEngine` (an `Engine` answering from a `World`) and `EngineConformance`, the suite every engine adapter and the fake both run | — |
| `testing.otel` | `captured_spans()` (an in-memory provider past the SDK's set-once guard, tracing marked started, both restored) and `tracing_off()`: the seams a consumer's tests use instead of module state | `otel` |

The modules without an extra import the standard library only, so `import platform_kit.notify`
loads no third-party module.

The reasons behind four planes, and what was ruled out for each, are in `docs/`:
[`plugins.md`](docs/plugins.md) (the R1-R10 loader contract), [`packs.md`](docs/packs.md) (the
pack loader on top of it), [`rate-budget.md`](docs/rate-budget.md) and [`config.md`](docs/config.md)
(the knob taxonomy).

Every plane that can fail says so somewhere a caller can watch: `Delivery.recorded` and an
`on_degraded` hook for notify, `BudgetStats` for the budget, an exit code of 2 ("did not finish
looking") for the watch runner, the config CLI and the notify CLI, never 0.

## A budget refusal is a primitives-kit error

```python
import primitives_kit
from platform_kit.budget import PgWindowBudget, Window

try:
    await budget.acquire()
except primitives_kit.BudgetError:  # BudgetExhausted or BudgetUnavailable, from any library
    ...
```

`platform_kit.budget.BudgetExhausted` and `BudgetUnavailable` subclass the primitives-kit classes
of the same name, so a caller that catches the shared tree needs no translation layer.

## Install

Pin a release tag of this package and the extras you use. The source sits in a subdirectory of the
workspace repository:

```toml
# uv
[project]
dependencies = ["platform-kit[service,sql]"]

[tool.uv.sources]
platform-kit = { git = "https://github.com/mjdevaccount/groundwork", tag = "platform-kit-v0.6.0", subdirectory = "packages/platform-kit" }
```

```text
# pip / PEP 508
platform-kit[service,sql] @ git+https://github.com/mjdevaccount/groundwork@platform-kit-v0.6.0#subdirectory=packages/platform-kit
```

The `sql` extra brings `primitives-kit` with it, and `packs` brings `pack-contracts`: the wheel
names each by a direct reference to its release tag, so pip never asks an index for it (0.1.0
named primitives-kit bare; do not pin 0.1.0). uv resolves them from this workspace at the same
commit as platform-kit. A project that ALSO pins one of them at its own tag (directly or through
another library) names one URL for it twice: pin it at the platform-kit tag (workspace README,
"Consuming several packages"), or settle it with `[tool.uv] override-dependencies`.
