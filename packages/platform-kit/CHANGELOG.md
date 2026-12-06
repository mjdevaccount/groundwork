# Changelog: platform-kit

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are tagged
`platform-kit-vX.Y.Z`.

## [Unreleased]

## [0.42.1]

### Fixed

- `textfile`: `malformed` refuses a HELP line whose backslash is not `\\`, `\n` or `\"` (a trailing one
  included). expfmt reads any other escape as "invalid escape sequence" and the collector drops
  the whole file, so `write` wrote text node_exporter never served.

## [0.42.0]

### Changed

- `textfile`: `textfile.write` reads the other `*.prom` files in its directory before it writes, and refuses
  (ValueError, nothing written) text the collector's merge would drop: a family whose HELP or TYPE
  disagrees with another file's, a series another file already carries, or a name a
  summary/histogram's `_sum`/`_count`/`_bucket` claims across files. Two explicit HELP texts that
  differ set `node_textfile_scrape_error` ("inconsistent metric help text"); the rest are dropped at
  gather with only a log line, so nothing else would say so. A writer whose new version renamed its
  file and left the old one behind broke a scrape this way. The rules follow expfmt: a missing HELP
  is its own value, an empty one is none, HELP keeps trailing blanks and is unescaped; only a
  summary/histogram folds its suffixes (`_total` never folds); a family with no samples merges
  nothing. Every sibling is compared, even one `malformed` rejects (the collector still merges an
  uppercase TYPE or a duplicate series). `check=False` still opts out.
- `write(..., peers=[globs])`: a family split across files (one per instance) whose HELP or TYPE
  changes names its peer files, which may then lag the change. Without it every writer is refused
  against the others' old text and none can move first. Series and suffix claims still count; a
  bare string is a TypeError (it would iterate as characters, and `*` matches every file).
- Fails closed: a directory that cannot be listed, or a sibling `*.prom` that cannot be read
  (a dangling symlink included), is an `OSError` from `write` and a new `put` rc 2 (could not look,
  nothing proven), never a silent pass. `put`'s family-clash scan used to skip an unreadable
  neighbour. Only a file removed mid-scan is skipped.

## [0.41.0]

### Fixed

- `daemon.heartbeat.HeartbeatFile.run` (the `start_task()` ticker) no longer writes the liveness file
  on the event loop. `open(path, "w")` truncates, and under host I/O pressure the truncate waits on
  the filesystem journal: a consumer measured 1-3 s, every one of its 21 event-loop stalls in a day,
  held by the ticker meant to prove the loop alive. The write now runs on a worker thread
  (`asyncio.to_thread`); the `on_beat` hook still runs on the loop thread.

### Added

- `HeartbeatFile.abeat()`: the throttled beat for code on an event loop (write off the loop, hook on it).
- Write timing: `last_write_s`, `slow_writes`, and a `heartbeat_write_slow` warning for a write of at
  least `slow_write_s` (default 1 s), so a disk stall the loop no longer feels stays readable. The
  clock is injectable (`timer=`, default `time.perf_counter`).

## [0.40.0]

### Added

- `service.serve`: an ASGI app awaited on the CALLER's event loop. `build_server(app, budget=,
  **uvicorn_kw)` -> `QuietServer` (uvicorn with its own signal capture off: the caller's term guard is
  the one signal owner); `serve_until_cancelled(server)` turns a cancel of the awaiting task into
  uvicorn's graceful shutdown (stop accepting, drain in-flight requests, lifespan shutdown) and only
  then re-raises; a server that never started is `SystemExit(3)`. `StopBudget` (`config.Domain`
  "serve": `SERVE_GRACEFUL_S`, `SERVE_STOP_GRACE_S`, `SERVE_STOP_MARGIN_S`) refuses at construction a
  graceful wait plus margin past the container's stop grace, and `build_server` holds an explicit
  `timeout_graceful_shutdown` to the same budget (`check_stop_budget`). The `service` extra gains
  `uvicorn`.

## [0.39.0]

### Added

- `watch.worklist.judge(counts, unhealthy, window=)`: a window of `sqlkit.worklist_*` verdicts as one
  `Probe` -- any jammed pass DOWN, any filling WARN, no verdict of any kind INSUFFICIENT (the plane is
  silent, not clean), else OK; the detail names each jammed or filling list once.
- `daemon.gauge_publish.GaugePublisher` grows the process-side residue every consumer re-wrote:
  `publish(daemon, gauges)` (schedules the async write inside a running loop, held in `pending`;
  writes synchronously on a thread with no loop; never raises), `read_render(now=, live=, age=,
  on_error=, timeout_s=)` (a read that fails or outlives `timeout_s` renders the live rows alone
  and counts ONE error) and `prune(older_than_s)` -> `PruneResult(aged, unrenderable)` or None when
  it could not run. `PublishHooks` gains `unreadable` and `prune_failed`.

## [0.38.0]

### Added

- `watch.surfaces` (core, stdlib): the three-column table (what fails silently, where it lands, who
  watches it from outside) as data. `Surface` rows the consumer derives; `attach(rows, layers=,
  kind_wide=, via=)` joins every watcher layer, the kind-wide watchers and the watchers of the rows
  a row feeds; `unwatched()`, `unwatched_by_kind()` (every declared kind present, an undeclared one
  refused), `stale_keys()` (a watcher declared for a surface that is gone), `in_pool()` (exact or a
  `<prefix>-*` template) and `bad_refs(rows, pools)` (a watcher that is not `<scheme>:<name>` or
  names nothing in its pool).

## [0.37.0]

### Added

- `sqlkit.probe` (extra `[sql]`): `arm_lock_ceiling(session, ms=)` (`SET LOCAL lock_timeout`, so a
  health probe errors fast instead of queueing behind a maintenance lock and reading as "down"),
  `SinkCheck(key, schema, table, ts_col)` (identifiers validated at construction) and
  `latest_row_ages(session, checks, lookback=, now=)`: each sink's newest row and its age in ONE
  statement, every read bounded to the window with bound parameters so partitions prune; no row in
  the window is `age_s=None`.
- `queue.pgmq.queue_status(depth, oldest_age_s, dead_letter, thresholds)` and `QueueThresholds`:
  ok / warn / down by depth and head-of-line age; an unreadable depth is down, a recent dead letter
  is at least warn, an unknown dead-letter count adds nothing.
- `windmill.admin_job` (extra `[windmill]`): one admin-run job declared once. `build(kind, kw)` is
  the ONE reading of its keywords (the `AdminRuns.declare` spec + an `AdminJob` with its cron
  `Beat`s, six-field crons and identifier params enforced), `render_flow(job, target)` the flow
  (one step on the shipped `post_admin_run` template, the shed retry as its own copy, the failure
  handler, input defaults baked into the step's expression) and `render_beat(job, beat, target)`
  its schedule (`no_flow_overlap` from `cron.needs_no_overlap`). `Target` carries the deployment:
  service URL, key variable path, handler, timezone, owner email; nothing defaulted.

## [0.36.0]

### Added

- `daemon.build_clock.BuildClock(prefix, what=, phases=, extras=)` (core, stdlib): an on-demand
  build's cost by phase (`P_seconds{phase}`), declared extra gauges, `Ps_total{outcome}`,
  `P_last_attempt_failed` (a STATE: holds until a real success) and `P_inflight_seconds`, owned
  per `running()` block so a cancelled queued build cannot clear a hung one's clock. Absent until a
  build starts; the cost gauges absent until one finishes. Undeclared phases/extras are refused.
- `sqlkit.json_value()` (a jsonb value a codec-less read handed back as text, decoded) and
  `sqlkit.jsonable()` (JSON-native python for a response body: ISO datetimes, sorted sets, tuples
  as lists; everything else untouched).
- `service.admin_run.ceilings(specs, measured)`: each declared kind beside its measured p50/p95
  and `ceiling_is_real` (seconds vs milliseconds converted); an unreadable ledger (None) is None
  per row, never the "no runs yet" shape.
- `lanes.freshness.run_arm(state, last_run=, limit_h=, clock=, now=)`: over an `ok` output verdict,
  no finished run of the lane's own inside the limit is STOPPED (a shared table's other writer
  must not vouch for a dead schedule); an uncountable silence or no limit is `unknown`.

## [0.35.0]

### Added

- `watch.registrants` (core, stdlib): populate a watchdog registry by DISCOVERY.
  `discover(root, pkg, marker, skip=)` reads source and returns the modules whose text matches the
  caller's registration marker; `load(modules)` imports them. Finding none raises
  `NoRegistrantsError` (an empty registry is not a quiet one); a registrant that cannot import
  propagates. A new watchdog module is found without a hand-kept import list.
- `watch.state.WatchdogStateStore.uncovered_failures(now=, jobs_table=, kind=, key_arg=,
  cooldown_s=, lookback_h=)`: the failing triggers (a watchdog, or `<watchdog>/<subject>` for each
  stored subject) that no follow-up job of `kind` in the caller's job table covers. A naive or
  missing `now` is refused; the job table name is validated, kind and key bound.
- `sqlkit.column_watch.scope` (core, stdlib): what the column watch is NOT looking at.
  `ScopeRules(exact=, prefix=, fragment=, backlog=)`, every reason non-blank, frozen;
  `classify_scope(with_rows, watched, rules)` splits every table carrying rows into watched,
  excused, backlogged or UNDECIDED and names a backlog entry that outlived its condition;
  `unreadable()` is the verdict with None counts.
- `sqlkit.column_watch.reads.scope_probe(rules, min_rows=, sql=)`: the live `Io.scope` over the
  catalog, read in a savepoint; a failed read is `unreadable()`, never zeros. `SQL_TABLES_WITH_ROWS`
  is the plain-Postgres default; a host with its own row estimate passes its statement.

## [0.34.0]

### Added

- `service.route_paths` (stdlib `ast`): where a FastAPI route is mounted, read from source.
  `prefixes({rel: ast.Module})` composes each module-level router's own prefix, every
  router-to-router `include_router(prefix=)` above it and the application's prefixed include,
  recursively; `router_prefixes(tree)` reads one module. What it cannot place raises
  `PrefixNotStatic` (a non-literal prefix, an unresolvable include that would move paths, a router
  mounted twice, a cycle, a receiver built inside a function), never a guessed "". A must-fire
  test imports the same sources and checks FastAPI serves the paths it read.
- `daemon.gauges.LabelCounter(other=)`: a value outside the closed set is counted under `other`
  instead of raising (for values a library reports, such as failure reasons); `totals(roles)`:
  every (role, value) running total, zeros included, so a quiet series reads 0 and its absence
  means the writer stopped; `snapshot()`.
- `http.image.refused_lines(metric)`: `REFUSED` as exposition lines, one series per reason,
  absent until the first refusal; the metric name is the caller's.
- `otel.tracing.statement_spans_attached()` / `statement_span_lines(metric)`: `trace_engine`'s
  verdict is kept, None until it ran with tracing started, and rendered 1/0 so an instrumentor
  that refused the engine (statements dark, one log line) is a gauge a rule can read.

## [0.33.0]

### Added

- `hostops.fence` (core, stdlib): the server-side change fence for a box's operations API.
  `read_mode(path)` reads the one switch (off / observe / enforce) at request time and fails
  closed: a missing file is observe, an unreadable, non-UTF-8 or unknown value is enforce.
  `decide(route, tier, emergency, mode=, evaluate=)` asks an injected evaluator: enforce refuses
  a closed fence (423) and one that could not be evaluated (503), observe runs and records
  `would_refuse`, a non-blank reason crosses. `Recorder` writes every decision down before
  anything runs: an audit line, `<prefix>_total` and a last-decision timestamp through
  `textfile.write`, and a push for a crossing. Neither the audit line nor the push carries the command
  text (a credential can ride in it): both carry its length and a sha8.

## [0.32.0]

### Added

- `textfile` (core, stdlib): node_exporter textfile metrics, one writer instead of one per probe.
  `write(directory, name, text)` is atomic (a dot-prefixed sibling temp file, fsync, `os.replace`),
  world-readable (0644: an unprivileged exporter never reads a 0600 file, and the series silently
  never appears), LF only, and refuses a name that is not a bare `*.prom` or text the collector would
  drop the WHOLE file for. `malformed(text)` names each such line (a carriage return, a client-side
  timestamp, a second or late TYPE/HELP, an unknown type, a value Go's ParseFloat refuses, a
  duplicate series). `parse` is the lenient reader (a non-float value is NaN, never 0), `families`
  the declared and sampled family names, `escape_label` the label-value escape (now also the one
  `daemon.gauges` renders with). `put(directory, name, text, exporter_url=, prefix=)` writes and
  then asks the exporter: the file's `node_textfile_mtime_seconds` and every pushed series must come
  back out, or the previous file is restored and the put refused (`Put.rc` 1); an exporter that does
  not answer is rc 3, written but unproven. It refuses a name outside the pusher's `prefix`, an empty
  body, an exporter-owned `node_*` family, and a family another file in the directory declares.

## [0.31.1]

### Fixed

- `[service]` and `[otel]` exclude `opentelemetry-api` 1.46.0: fastapi 0.165 imports
  `opentelemetry._logs` as a core dependency and 1.46.0 breaks it at runtime (`get_logger`
  TypeError, fixed in 1.46.1). Excluded, not capped (groundwork#111).

## [0.31.0]

### Added

- `daemon.publish` (`[daemon]`): `ThreadedPublisher`, a best-effort side publisher for a SYNC,
  latency-sensitive caller. Its own asyncio loop on a daemon thread, fed through a bounded queue:
  `publish(subject, payload)` never blocks and never raises, and every copy that does not reach the
  wire is counted in `dropped` (a full queue, a publish before the loop is up, the message in hand
  when the link fails, what is still queued at `stop()`, a publish after it). The connection factory
  is the caller's (`functools.partial(nats.connect, url, ...)`); `None` is the disabled publisher, a
  no-op that spawns nothing. Reconnects on any error `retry_s` apart, closing the old connection.
  `stats()` -> `PublishStats(enabled, published, dropped, queued)`. Event names:
  `<prefix>_connected`, `<prefix>_reconnect` (`err`), `<prefix>_dropping` (`dropped`, on the first
  drop and every `drop_log_every` after).

## [0.30.0]

### Added

- `config.overrides`, the runtime side of typed config beside `config.knobs`. Every table, trigger,
  setting and graded-table name is an argument; the DDL is the consumer's migration, and each store
  documents the shape it reads with a `*_ddl()`.
  - `ledger`: `OverrideActor` (who/why; the `sql:` unattributed mark is reserved), `LedgerSpec`, and
    the attribution watch `judge()`: a missing, disabled or re-argued audit trigger, or a table value
    out of step with its newest ledger row, is DOWN; a write in the window with no actor is WARN.
    `listing()` is the ledger as an operator reads it, carrying that verdict from the same read.
  - `view`: `view(domains)`, every knob's effective value and source, the fingerprints and the
    source roll-ups; `judge_drift()`, a TUNABLE the deployment sets by env held against the
    consumer's declared overrides (UNDECLARED / MOVED / STALE).
  - `graded`: `domains_for()` (the stamp set, derived from `affects`), `stamp()` (fingerprint over
    the fingerprinted classes + the values it stands for), `judge_unstamped()` (a row written after
    the stamp shipped with no fingerprint, a fingerprint that does not resolve, a writer that does
    not stamp).
  - `store` (`[config]` + `[sql]`): `OverrideLedgerStore` (transaction-local attribution, active,
    recent, between, diverged, triggers, unattributed), `ConfigVersionStore` (record, resolve, audit
    per graded table), `FlagStore` (named on/off switches). Tested against a real Postgres.
- `sqlkit.identifier(name, what)`: a consumer-supplied bare column or trigger name, validated because
  it is interpolated (the `qualified` twin for a name with no schema).

## [0.29.0]

### Added

- `sqlkit.column_watch`: a column that has never been non-NULL is a producer nobody wrote. `run(session,
  ColumnWatch, Io) -> watch.spec.Probe` asks every watched table which value columns have at least `min_rows`
  rows in the window and no value among them, then asks the same once per DECLARED producer of a partitioned
  table (a strict superset: a column dead table-wide is not re-reported). Five declarations, each of which
  EXPIRES into a finding: a watched table that disappears (absent), an allow-list entry whose column carries
  values or names nothing (stale / phantom), an undeclared producer value, a not-written-by-construction column
  the producer now writes (contradicted), a closed producer era with a row after its end (reopened). Every
  did-not-look state (an unreadable table, a declared producer with zero rows, a window too thin) is
  INSUFFICIENT, never a quiet OK. The evidence is the probe's metrics (`n_allowed`, `suppressions`,
  `exclusions`, `closed_partitions`, `scope_coverage`, ...). Standard library.
  - `verdict(metrics, Findings, window=, wording=)`: the pure ladder; `Wording` holds every rung's sentence
    (`str.format` with `n`, `shown`, `days`, `min_rows`), so a host's remediation hints stay its own.
  - `never_nonnull`, `classify_suppressions`, `judge_partitions`, `watch_closures`, `partition_key`,
    `unwritten_by_every_live_producer`, `not_written_keys`, `Closure`, `Window`, `Io`, `ColumnWatch`.
  - `reads` (`[sql]`): `Reads`, the SQL `Io` -- the row floor as `count(*)` over a `LIMIT min_rows` subquery
    (capped, so not a table size), one `EXISTS` per column (none under the floor), the undeclared-producer
    EXISTS (a NULL producer counts as undeclared), the reopened read bound at `day_end(last_day)` (default:
    the next UTC midnight). Table names pass `sqlkit.qualified`; columns are quoted; values are bound.

## [0.28.0]

### Added

- `daemon.gauge_store`: the gauge store's statements for a caller-named `schema.table` (validated,
  it is interpolated), every one rendered in `named` (`:x`) or `pyformat` (`%(x)s`) binds from ONE
  template so a loop's writer and a thread's writer cannot drift: SET a gauge row, ADD an increment
  to a `_total` row (a NULL on either side keeps the other, never 0), retire one series, prune rows
  observed before a cutoff, read every row, and the transaction-scoped (`SET LOCAL`) statement and
  lock timeouts a transaction-pooling proxy accepts where a startup `options=` is refused.
  `GaugeStore` (sync) and `AsyncGaugeStore` run them through the caller's executor, a
  `(sql, params) -> rows` callable or its async twin, so the library imports no driver; a row the
  exposition could not render is refused before any statement runs. `ddl(table)` is the shape.
- `daemon.gauge_publish.GaugePublisher`: one process's writes into that store. A `Total` lands as
  the increment since its last landed write (reserved first, given back when the transaction does
  not commit, CancelledError included); every series the process wrote is re-vouched with its last
  value at least every `vouch_s`, so an event-written series never ages into a prune; `retire=`
  deletes a moved series in the same transaction and forgets it; one unrenderable series is left
  out and the rest land. `write` never raises; `write_sync` raises for its caller to judge.
  `PublishHooks` carry `refused` (first per reason), `failed` (first per streak), `recovered` and
  `retired`. Standard library.
- `daemon.gauge_session` (`[sql]`): `session_execute`, `SessionTxn`, `session_store` and
  `session_unit` put the store and the publisher on an async SQLAlchemy session.
- `daemon.gauges.render_rows()` and `exposition_line()`: the store's rows as Prometheus text, one
  `# TYPE` per family (`counter` for a `_total` name), the caller's live rows joining their families
  but never the age, an optional derived per-daemon age (`AgeSeries`, the name and HELP the
  caller's), and every row that cannot render COUNTED and handed to `on_error`, never dropped.

## [0.27.0]

### Added

- `queue.pgmq` (`[sql]`): pgmq's message operations and every queue's health, on the caller's
  session. Nothing commits, so a handler that acks one stage and sends the next on one session gets
  the transactional outbox. No LISTEN/NOTIFY and no prepared statements of its own: it works behind
  a transaction-pooling proxy. Queue names are arguments; the library creates and names none.
  - `PgmqQueue`: `send`, `send_delayed`, `read` (`msg_id`, `read_ct`, `message`), `delete`,
    `archive`, `set_vt`, `depth`. Every overloaded bind is cast (`send`'s delay and `set_vt`'s
    timeout are integer-or-timestamptz overloads: an uncast bind is `AmbiguousFunctionError`). A
    `depth` that answers no row raises `LookupError`, never 0.
  - `queue_metrics()`: one row per queue from `pgmq.metrics_all()` in one round trip, so a queue
    is tracked the moment it exists. pgmq keeps no dead-letter count; with `dead_letter_fn` named,
    each row carries the archives inside `dead_letter_window` (default 48h), else `dead_letter` is
    None. `QueueMetrics` is frozen.
  - `dead_letter_ddl(name, security_definer=, default_window=)`: the statements creating that
    counter function (the window argument has a default, so `CREATE OR REPLACE` over a counter that
    already has one succeeds; a definer counter is revoked from PUBLIC). It loops
    `pgmq.list_queues()`, so a queue created later is counted with no new grant.
- The `pgmq` client is a DEV dependency only: the suite installs pgmq SQL-only from the script it
  ships. It is not the runtime client: constructing one reads `DATABASE_URL` / `PG_*` from the
  environment, its `init()` runs `CREATE EXTENSION` unless told not to (a health read must not be able
  to run DDL), `send` answers `-1` when no row comes back, it keeps no dead-letter count, and it
  would add psycopg and orjson to `[sql]` for seven one-statement calls.

## [0.26.0]

### Added

- `sqlkit.migrations`: a numbered-SQL migration tree held to account against the live database it
  built. Every table name, schema list, directory, message hint and watch id is an argument; the
  ledger DDL stays the consumer's migration (`ledger_store.ddl()` documents the shape the reads
  expect). `sqlkit` became a package; `platform_kit.sqlkit` imports are unchanged.
  - `files`: `NNN_slug.sql` discovery in numeric order, `bundled_max()`, `file_for()`, `file_sha256()`
    (the file's BYTES, what a migrator records).
  - `ledger`: `classify()` (applied / unverifiable / edited / pending / orphan), `verdict()`,
    `judge()` (DOWN on an image ahead of the ledger, a rowless file under the contract, an orphan
    row or an edited file; WARN on a hashless row under the contract or a legacy gap), `report()`
    for a CLI and `probe()` (INSUFFICIENT without a tree, UNKNOWN when the ledger cannot be read).
  - `rollback`: `Rollback.decide()` / `plan_text()` / `run()`, the block executed and the ledger
    moved in ONE transaction, refused below or above the live max, without a block, or when the
    caller's per-statement `check` refuses; `rollback_statements()`, the one block parser a contract
    lint shares; `box_refusal()`, the wrong-machine guard read from a marker PATH.
  - `catalog`: `CatalogDrift` (`judge()`, `collect()`, `probe()` logging the drifted names on WARN),
    `parse_snapshot()`, `allow_rules()` / `load_allow()` (an entry without a `why` raises; the file
    format is the caller's parser), `compare()`.
  - `policies`: `declared_policies()` (replayed in order: a later remove out-votes an earlier add, a
    `DROP TABLE` retires the name, a commented line declares nothing), `compare()`, `judge()`,
    `probe()`.
  - `ledger_store` (`[sql]`): `LedgerStore` (rows with the two hash columns probed through
    `pg_catalog`, `live_max()` / `max_version()`, and the rollback's three writes) and `ddl()`.
  - `catalog_store` (`[sql]`): `catalog_lines(session, schemas, timescale=)`, `live_policies()`,
    `hypertables()`.

## [0.24.0]

### Added

- `jobs.queue`: a Postgres job queue on ONE table that is the queue, the progress store and the
  result store. A worker claims with `FOR UPDATE SKIP LOCKED` and polls (no LISTEN/NOTIFY, so it
  works behind a transaction-pooling proxy). The table names, the session factory, the trace-id
  read, the kinds and the lanes are arguments; the caller's telemetry is `Hooks` (a `Unit` per run,
  failure and degraded marks, a structured logger whose event names a consumer keeps). The DDL is
  the consumer's migration; `jobs.queue.store.ddl()` documents the shape.
  - `KindRegistry` (strict, over `registry`), `JobCanceled`, `JobEnqueueFailed`, `parse_lane()`.
  - `heartbeat`: `Heartbeat` beats from its own OS thread behind a `Writer` protocol, so a CPU-bound
    handler cannot starve it; `DbapiWriter` (any `pyformat` DB-API connection factory; every beat
    commits, so a non-autocommit connection cannot hold the job row's lock in an idle transaction);
    `MemoryWatch` (the cgroup-v2 peak rides the beat with GREATEST; `job_memory_pressure` on the
    rising edge). Standard library.
  - `store` (`[sql]`): `JobStore` (create; `claim_next`, `start` and `open_running`, each honouring
    the singleton claim gate inside its own statement; `report` returning `cancel_requested`;
    finalize; `reap_stalled`, requeue while attempts remain, else fail) and `GateStore`.
  - `journal` (`[sql]`): `StepJournal`, the completed-step record a retry skips; a raised step is
    unrecorded and the skip is a whitelist of states.
  - `client` (`[sql]`): `JobQueue` (enqueue raises when nothing was recorded; progress and the
    finalizers never raise; retry-safe kinds; ONE `stall_s` for every reaper over the table, at
    least two beats; `beat()` builds every heartbeat with the queue's hooks; `eta_history` feeds
    the ETA tracker) and `PhaseClock`, per-phase totals.
  - `worker` (`[sql]`): `Worker(writer=)`, the serial claim-run-finalize loop with an event-loop ticker as
    the heartbeat's fallback and the stall reaper at start and while idle.
  - `background` (`[sql]`): `BackgroundRuns`, accept-then-run in process with single-flight per
    kind, `GateHeld` and `OtherRunOpen`.
  - `eta`: the per-step ETA model (None, never zero, when it cannot say), `EtaTracker`, and
    `judge()`, the verdict on the realized error of published ETAs. `gate`: the claim gate's
    health verdict. `hold`: a held or draining consumer reads as maintenance. Standard library.

### Changed

- `docs/plugins.md`: this module is the one plugin engine and the pack path the one door between
  distributions; a library does not discover (it takes built-ins its host hands over), replacing
  "what is shared is the contract, not one package". Invariant 6 and a ruled-out row say the same.

## [0.23.0]

### Added

- `jobs.judge.failing(runs, *, is_managed_skip)` and `jobs.judge.latest(runs, *, n=2)`: the
  sustained-failure verdict over `Run`s. A schedule is failing when its latest run did not succeed
  and the one before it did not either (a schedule with one run in the window fails on that one);
  a `skipped` run is not a run, and a run no schedule fired is not a schedule's. `is_managed_skip`
  is the caller's predicate for a failure refused by design; it is asked only about a schedule's
  latest run once the two-run rule has found it failing, so a predicate that reads the stored
  result costs one read per failing schedule. `Failing(path, last)` results come in the order of
  each schedule's latest run, newest first; runs are ordered by start (creation when unknown), the
  same key as `Engine.runs`.
- An import-linter contract, `jobs-engine-neutral`: `platform_kit.jobs` imports neither
  `platform_kit.windmill` nor `platform_kit.testing`, so the port and its judges name no engine.

## [0.22.0]

### Added

- `daemon.loop_lag` (standard library): `LoopLagMonitor`, an asyncio event-loop lag sampler. A
  task sleeps `interval_s` and records how late it woke: the last lag, a rolling maximum over
  `window_s`, the stalls (a lag of at least `stall_s`) and the stalled seconds, read by
  `snapshot()` and turned into `daemon.gauges` readings by `LagSnapshot.gauges(prefix)` (lags are
  None before the first sample and after a stopped sampler's window, never 0; `running` says
  whether a sampler is live). A watcher thread notices an overdue sampler and captures, while the
  loop is still held, the loop thread's innermost frames (source lines read afterwards, on the
  loop, so the capture never waits on the held GIL per file) and the work in flight; `on_stall`
  receives a `Stall` with the measured lag, the in-flight labels newest first and the stack. A
  raising hook is counted and logged once. `track(label)` marks work in flight;
  `LagTrackingMiddleware` is a pure ASGI middleware that tracks every http and websocket request.

## [0.21.0]

### Added

- `daemon.cadence` (standard library): `every()`, the async cadence loop (a callable interval is
  re-read each round; a raising body is a warning line with its stack and the rhythm is kept;
  the body may return `Next.AGAIN` or `Next.STOP`; `sleep_first` for a flusher); `coalesced()`,
  the wake-driven loop (run, wait for a wake at most `floor_s`, throttle, so a burst of wakes is
  one run, and a wake during a run is kept for the next round); `WakeFanout`, per-key wake events
  with one own event per consumer loop (a shared event let one loop's `clear()` eat another's
  wake); `EventLog`, the structlog-style logger protocol.
- `daemon.wake` (extra `[daemon]`): `pg_listen_forever()` and `nats_wake_forever()`, a LISTEN or
  a NATS subscription held for process life whose only job is to wake something. A `SELECT 1` /
  `flush` keepalive detects a half-open link, any error reconnects `retry_s` later, the
  connection is closed on every exit including cancellation, and `on_state` follows the
  connection for a gauge. The connection factory is the caller's, already bound to its address
  and session settings: the module imports neither driver.
- `daemon.producers` (standard library): `SharedProducers`, a compute-once cache of live values.
  N readers of a key share ONE background producer that rebuilds on its cadence; a fresh key's
  first read waits up to `first_wait_s` for the first build; a producer no reader touched for
  `idle_ttl_s` retires itself. `stats()` counts running producers, builds that raised (the last
  value is kept) and builds that returned None, for a caller to render as counters.

### Changed

- `daemon.loop.EventLog` is now `daemon.cadence.EventLog`, re-exported from `daemon.loop` under
  the same name.

## [0.20.1]

### Fixed

- `service.auth.policy.DenialLedger.restore(rows)`: a consumer hands back the rows of a
  `take_denials()` whose store write failed, and they rejoin the next drain. Without it a failed
  flush dropped those denials for good and the next flush, with nothing new to write, read as a
  clean one: the durable ledger under-counted and said it was complete.

## [0.20.0]

### Added

- `service.auth` grows from the API-key guard into an identity and permission model (the
  `service` extra unless noted):
  - `service.auth.principal`: `Principal` (who, by which kind of credential, holding which
    permissions), `Role`, `Permission`, `PrincipalKind`; frozen value types.
  - `service.auth.authenticators`: one authenticator per credential type: `ApiKeyAuthenticator`
    (header, name and usage ledger injectable) and `JwtAuthenticator` (any verifier, a
    `role_for_email` lookup); `authenticate()` walks a chain; `KeyUsage` / `KEY_USAGE` record
    which key fingerprint was last presented and how often, in process, for a caller to fold
    into its own ledger.
  - `service.auth.roles`: `RoleResolver` (default role for an unmapped identity),
    `parse_permissions()`, `parse_role_map()`, `owners()`.
  - `service.auth.target`: `TargetPolicy` (the anonymous permission set a deployment is moving
    toward) and `target_from()`.
  - `service.auth.readiness`: the shadow-to-enforce check: `evaluate()` reads the observed
    anonymous traffic against the target and names each blocker; `Terms` carries the
    consumer's own setting, table and verifier names into the blocker text; `plane_writes()`.
  - `service.auth.policy`: route-declared policy: `requires()` / `requires_identity()`
    (declarations collected per module, `declared_map()` / `declared_fingerprint()`),
    `install(app, chain=, anonymous=, mode=, target=)` with `AuthMode` (shadow or enforce),
    `DenialLedger` / `LEDGER` (denials by route and plane, `denial_key()`; `take_denials()`,
    `take_checks()` and `take_machine_writes()` drain DELTAS since the last drain), `principal_of()`,
    `caller_hints()`. An anonymous caller's key reads `had=anonymous:` in memory and in the store.
  - `service.auth.anon_watch`: anonymous reads counted per surface (`watches_anonymous()` as a
    route dependency, `note()` for a transport outside the router; neither refuses), and
    `present()`, the posture an unauthenticated reader may see with identities redacted.
  - `service.auth.jwks` (the new `auth` extra, `pyjwt[crypto]` + `httpx`): `JwksVerifier(certs_url,
    audience, issuer)`, the key set cached for a TTL, a failed fetch kept as `probe()`'s reason; `cloudflare_access()`,
    one identity-proxy vendor as an adapter, with `CLOUDFLARE_ACCESS_HEADER`.

  - `service.auth.users`: user administration over two layers, the sign-in directory
    (`MemberDirectory`) and the role table (`UserStore`): `list_users()` (the joined view;
    directory-only identities shown with the default role, an unreadable directory degraded to
    read-only and logged), `add_user()`, `set_role()`, `remove_user()`; `GuardViolation` refuses
    demoting or removing the last owner (through `add_user` too: it is an upsert) and revoking the
    actor's own sign-in; an unknown role is a `ValueError` before it reaches the table;
    `DirectoryError`.
  - `service.auth.directory` (`service` + `auth`): `AccessPolicyDirectory`, a `MemberDirectory`
    over one Cloudflare Access allow-policy: read-modify-write (fields it does not manage are sent
    back), an empty email list refused, several allow-policies refused, every request counted
    through `platform_kit.http`, every failure (an unparseable email rule included) a caller-safe
    `DirectoryError`.
  - `service.auth.store` (`service` + `sql`): `AuthStore(session, denials=, roles=, observation=)`
    over the consumer's tables: the denial ledger (`flush_denials` ADDS a drain's deltas on its
    two partial unique indexes and re-stamps `last_seen` whenever a flush carries a denial: a store
    that SET a process's running total with `GREATEST` read zero in the window after a restart while
    the same caller was still refused, `denial_summary`, `top_denials` in the in-memory ledger's shape, `browser_refusals`),
    the role table (a `UserStore`, plus `role_map()`), the observation window
    (`bump_observation`, reset on a new rule set); `ddl()` one statement per item.
  - `service.auth.key_usage` (`service` + `sql`): `KeyUsageStore(session, table)` (`merge` with
    `last_seen_at` never moved backwards, `all` with database-clock `idle_seconds`), `ddl(table)`,
    and `flush_once(usage, session_maker, table)`, one fold of a `KeyUsage` into the ledger.

### Changed

- `policy.denial_key` lives in `service.auth.readiness` (stdlib), so the SQL store shares it;
  `policy` still imports it.
- `service.auth` is a package. The API-key guard moved to `service.auth.guard` and is re-exported
  from `service.auth`, so `from platform_kit.service.auth import ApiKeyGuard` is unchanged.

## [0.19.1]

### Fixed

- `notify.spool`: a digest line separates title and body with ` — ` (U+2014, `DIGEST_SEP`), the
  bytes the shell writer of the same file already appends; 0.19.0's ASCII ` -- ` made one digest
  hold two shapes.

## [0.19.0]

### Added

- `notify.spool` (stdlib): the spool contract, documented in the module as a file format. The night
  spool and the undelivered spool (`<ns>.msg`: title, priority, tags, fired HH:MM, and in the
  undelivered spool the topic, then the body; written to a dot-temp name and renamed), the digest
  line and the send-ledger line. `write_msg` / `read_msg` (the reference reader every writer is
  tested against), `append_digest`, `ledger_count` (None when blind, never 0) / `ledger_add`, and
  `header_safe()` (ASCII for an HTTP header or a shell's `curl -H`, never empty). Every writer
  returns False on an OSError and never raises.
- `notify.ntfy` (the `[http]` extra): `NtfyTransport(NtfyConfig, NtfyPolicy, counter=, inner=,
  now=)`, the pipeline's `Transport` over an ntfy server. p1 rides its own topic, p2 obeys the
  policy (night defer, publisher cap, quota reserve, each hold landing as a digest line), p3 is a
  digest line; a push the network refused or the server 5xx'd is spooled for a drain, except a
  market push or one with action buttons, which fails and says why. Requests are counted through a
  `platform_kit.http.RequestCounter`; the transport's own silent paths (`spool_write_failed`,
  `ledger_write_failed`, `quota_probe_blind`) are in `stats` and `render_lines(metric)`.

### Changed

- Relative to the copy it was lifted from: the night spool's title and tags are made header-safe
  like the undelivered spool's (a flush puts them in a header too), the night spool is written
  atomically, and a digest line separates title and body with ` -- ` (ASCII; reverted in 0.19.1).

## [0.18.0]

### Added

- `daemon.gauges` (stdlib): the readings a worker writes into a shared row store. `Gauge` (a
  point-in-time value, set) and `Total` (a counter: this process's running total since it started,
  added), each refusing the other's name shape; `is_counter()`; `shape_error()` /
  `split_renderable()` (why a row could not be rendered; one bad series never costs the rest);
  `series_key()`; `LabelCounter` (a thread-safe counter per role and value over a closed value set);
  `Increments` (running total -> increment, reserved before the write and given back by `undo()`
  when it fails, `forget()` for a retired series), so a counter row summed over every process never
  loses a restart.

## [0.17.0]

### Added

- `http` (the new `[http]` extra: httpx): the one outbound client builder. `RequestCounter(metric,
  help)` counts every request per (client label, outcome) and renders Prometheus text lines into
  the consumer's own exposition (the metric name is required; a client that made no request
  publishes nothing). `async_client` / `sync_client` build an httpx client whose transport counts;
  `counted_transport` / `counted_sync_transport` wrap a transport someone else owns; `bearer()`
  returns `{}` for an empty token instead of a malformed header.
- `http.image`: the guarded fetch of an image URL the service did not write. `check_url()` refuses
  by address class (every resolved address must be globally routable; scheme, port and URL
  credentials checked), `fetch()` follows redirects itself one hop at a time with each hop
  re-checked, streams the body under a byte cap (a declared oversize refused before reading), and
  refuses a text/JSON/XML body. Every refusal is one WARNING naming host and reason and a count in
  `REFUSED`. Known residual: the name is resolved twice (here and by the client).

## [0.16.0]

### Added

- `otel.tracing.trace_engine(engine, *, skip_dep_check=False)`: `True` lifts the instrumentor's
  declared SQLAlchemy range, for a caller that has proved its SQLAlchemy works with it (a release
  declaring `< 2.1` attaches and emits statement spans on 2.1; the attach test runs that way on the
  workspace's lock). The default is unchanged: an out-of-range SQLAlchemy is refused, warned, `False`.

## [0.15.0]

### Added

- `otel.tracing.private_provider()`: a `TracerProvider` that is never set global, for an
  OTel-native vendor SDK to own. Handed none, such an SDK attaches to the global provider, so the
  process's spans are offered to the vendor's exporter and the vendor's leak into the trace store.

## [0.14.0]

### Added

- `otel` (the new `[otel]` extra: the OpenTelemetry API, SDK, OTLP gRPC exporter, the FastAPI,
  httpx and SQLAlchemy instrumentations, structlog).
  - `otel.tracing`: `setup(service_name, *, version, attributes, cap, tracer_name, exporter)`
    installs the process's provider once (a second call is a no-op; `OTEL_SERVICE_NAME` wins over
    the passed name), with a batch exporter and outbound httpx spans; it is dormant without
    `OTEL_EXPORTER_OTLP_ENDPOINT` and fail-open (a failure is one warning and `False`).
    `trace_engine()` attaches statement spans to one engine and returns whether the instrumentor
    reports itself attached: it refuses an unsupported SQLAlchemy without raising, which is now a
    warning and `False` rather than a log line saying "attached". `instrument_app()`, `tracer()`,
    `unit_span()` (attribute values coerced, None dropped) and `record_failure()` (status Error,
    `error.type`, an exception event).
  - `otel.sampling`: `BoundedTraceSampler` (a per-trace child-span budget, `DEFAULT_CAP` 2000,
    tracking cleared wholesale past `MAX_TRACKED`), `env_sampler()`, `span_cap(raw)`.
  - `otel.logs`: `add_trace_context`, `current_trace_id()`, `current_span_id()`,
    `shared_processors()` and `configure()` (structlog plus the stdlib bridge, root handlers
    replaced, exception frames without locals).
  - `testing.otel`: `captured_spans()` and `tracing_off()`, the test seams (state restored on exit).

## [0.13.0]

### Added

- `io` (stdlib): `check_size()`, `read_member()` (a zip member refused on its declared size and
  stopped when it inflates past the limit), `MAX_DOWNLOAD_BYTES` / `MAX_MEMBER_BYTES`, and
  `append_daily()`, a day-rotated JSONL append stamped `received_at` from one clock read; an
  OSError is logged and returned as `False`, never raised.
- `sqlkit.worklist_assess()` / `worklist_report()` / `worklist_check()` and `WorklistHealth`: the
  verdict on one pass over a horizon work-list. JAMMED (a full scan that graded nothing) logs
  `<name>_worklist_jammed` as an error, FILLING (residue at half the cap) `<name>_worklist_filling`
  as a warning, through the caller's structured logger or the module's stdlib one. `note` receives
  every verdict, healthy included (`WorklistHealth.word` is `healthy`, never None), so a durable
  record can tell a healthy plane from one that never ran.
- `daemon.lock` (stdlib): `single_daemon_lock(connect, name)`, one process per role on a session
  advisory lock over the caller's direct connection (no driver imported). `LockHeld` names each
  holder; a keepalive ping that fails or does not answer within `ping_timeout_s` cancels the body
  and re-raises as `LockLost`; the close is bounded. `lock_key()` (63 bits of blake2b),
  `try_lock()` / `holders()` / `ping()` and `TRY_LOCK_SQL` / `HOLDERS_SQL` / `PING_SQL`.
- `windmill.shed` (stdlib): `SHED_STATUS`, `SHED_RETRY` (exponential 60..960s, 31 min, `retry_if`
  on the shed word and the step's own `ConnectError` only), `SHED_MAX_S`, `MAX_SANE_DELAY_S`,
  `delays_s()` / `window_s()` (Windmill's delay arithmetic, jitter at its low end).
- `windmill.cron` (`[windmill]`, now with croniter): `min_gap_s()` over a six-field cron and
  `needs_no_overlap(cron, window_s=)`.
- `service.shed.MaintenanceShed`: pure-ASGI middleware answering the run prefix
  `503 {"status": SHED_STATUS, "reason": ...}` with `Retry-After` while the caller's `is_armed()`
  says so. An `is_armed` that raises sheds nothing, is logged (`maintenance_shed_flag_unreadable`)
  and counted on the caller's `ShedStats`.

### Changed

- The `[windmill]` extra adds `croniter>=6.0`.

## [0.12.0]

### Added

- `windmill.push_plan`: what a `wmill sync push --dry-run --json-output` plan means, item by item.
  `parse()` reads the CLI's result object (anything else, or a `total` that disagrees with the
  changes, is `PlanUnreadable`, never "nothing to do"); `classify(plan, tree)` gives one `Row` per
  add/edit (`change`) and per deleted file of an item the tree still has (`file`: a tree change,
  never something to archive) or live-only item (`flow` / `script` / `schedule` / `trigger`), a gone
  item's own files folded into its one row. `diff_signs()` turns `--show-diffs` colour into a
  leading `+ ` / `- ` sign, the colour carried across lines as a terminal does.
- `python -m platform_kit.windmill push-plan PLAN_JSON [--tree DIR]` (the total, or one row per
  item) and `diff-signs` (a stdin filter). Blind (2), with nothing on stdout: a plan that is not
  the CLI's result (a change without a string `type` and `path` included), a tree that is not a
  directory, a tree directory that exists but cannot be listed (only an ABSENT directory means
  the item is gone: a delete classified against a tree nobody could read would read as a
  live-only item to archive), or `diff-signs` input that does not decode.

## [0.11.0]

### Added

- `platform_kit.jobs.AuditSink` and `WriteIntent`: the write half of the job-engine port. A writer
  calls `audit.before(intent)` before it sends anything (a sink that raises stops the write) and
  `audit.after(intent, error)` once the engine answered; the record lands in the CONSUMER's own
  append-only store. An intent carries the verb, the target path, a timezone-aware `at` and the new
  value's `value_digest` (12 hex digits of its sha256), never the value. `WRITE_VERBS` is closed:
  a verb joins when a consumer needs it.
- `platform_kit.windmill.write.WindmillWriter.set_variable(path, value)`: an audited
  `variables/update/{path}` carrying the value only, so a secret variable stays secret and is
  re-encrypted by the server; a missing variable is `not_found`, never created. Every failure is
  one `EngineBlind` reason, recorded in `after` and then raised; a 429/502/503/504 is retried
  (the write is idempotent).

### Changed

- `platform_kit.windmill._http`: the token, retry, no-redirect and classification path is one
  module shared by the reader and the writer. `client` re-exports `RETRY_STATUSES`, `Transport`
  and `urllib_transport` unchanged.

## [0.10.0]

### Added

- `platform_kit.windmill.sql`: the ONE text of the Windmill v2 job queries, for readers that must
  use SQL (a sweep check, an exporter, a Grafana panel, a verify contract). `failures` (top-level
  runs failed in a window; `managed=exclude|only|all` against a caller's result regex; `by=count`
  or `path`, one shared predicate), `latest` (each runnable's newest run), `schedules_last_run`
  (joined on `schedule.script_path`, the runnable, never `schedule.path`), `stale_failures`
  (latest run failed and still scheduled, any age) and `schedule_enabled`. A run is a top-level
  flow, script or single-step-flow job (a script schedule with retry runs as `singlestepflow`)
  with no parent; v2 tables only.
- Every query renders to one line led by its own tag (`/* pk-sql:NAME k=v */`, values
  percent-encoded). `check(text, fmt, key)` PARSES a JSON or YAML document; only values under
  `key` (the field the consumer runs: `rawSql`, `query`) may carry a `pk-sql:` marker, and each
  must be exactly one well-formed tag at its start, then what that tag renders to (SQL
  whitespace and one trailing `;` aside), compared as the consumer reads it. The key matches
  exactly, and a case variant of it (`RawSQL`) is refused: YAML readers ignore it, Go's
  encoding/json fills the field from it. A marker in any other field,
  a comment or a key is drift. `check` also counts the UNTAGGED values under the key, so an
  edited copy beside a tagged one the consumer stopped running (a Grafana target duplicated and
  the original hidden) shows as a higher count. What two readers of one file can disagree on is
  refused (exit 2): YAML anchors, aliases, explicit tags, merge keys, several documents,
  non-string keys, NEL/LS/PS and a mid-file BOM; keys equal once case-folded, in JSON and YAML.
  JSON nested past `MAX_DEPTH` (256) is refused at that fixed bound, never at whatever depth the
  interpreter's stack gives out (CPython 3.14 parses far deeper than 3.13).
- `latest`, `schedules_last_run` and `stale_failures` key a run on (workspace, runnable path), so
  one path in two workspaces never merges.
- `render` refuses a parameter Grafana would interpolate (`$name`, `${name}`, `[[name]]`; a bare
  `$` regex anchor stays allowed) and one holding the `pk-sql:` marker.
- Server floor: the `singlestepflow` job kind (Windmill migration
  `20251002151319_rename_singlescriptflow_to_singlestepflow`); checked live against CE 1.890.
- The YAML reader is `windmill.sql_yaml` (the `windmill` extra); rendering and JSON checks need
  only the stdlib.
- CLI: `sql NAME [--param KEY=VALUE]...` prints a query; `sql-check --key K --expect N
  --expect-untagged M FILE...` exits 0 clean, 1 drift (or a tagged total other than the REQUIRED
  `--expect`, a deleted tag; or an untagged total other than the REQUIRED `--expect-untagged`),
  2 blind (a file that is not .json/.yaml/.yml, unreadable or unparsable, or has no tag).

## [0.9.0]

### Added

- `platform_kit.jobs.Runnable`: a deployed script or flow (`path`, `is_flow`, `edited_at`) and the
  inputs it declares (`inputs`, each input's schema; `None` when not read, `{}` when it declares
  none), frozen.
- Three `Engine` reads: `schedule(path)` (one schedule as declared, its `args` read: `{}`, never
  `None`), `runnables()` (every deployed flow and script, `inputs` unread) and
  `runnable(path, is_flow=)` (one, `inputs` read; an archived one, or a library script with no
  main, is `not_found`). `runs()` takes `runnable=` (one runnable's runs). `FakeEngine` and `EngineConformance` cover all
  of them; the suite runs against `WindmillEngine` too.
- `WindmillEngine`: the reads above over `schedules/get`, `flows/list`, `scripts/list`,
  `flows/get`, `scripts/get/p` (server 1.890 row shapes, read from its source), and
  `variable(path)` (`variables/get_value`, adapter only: a non-string value is `bad_response`,
  an error names the path, never the value).
- CLI read verbs, each JSON, exit 0 or blind 2: `schedule PATH`, `runnables`,
  `runnable PATH --flow|--script`, `runs --since ISO|--hours H [--schedule] [--runnable]
  [--all-levels]`, `result RUN_ID`.
- `platform_kit.jobs.exact_path`: `runs()` refuses a `schedule=` or `runnable=` filter that is not
  ONE exact path (a `,`, a leading `!`, or empty), on every engine: Windmill reads its path filter
  as a `,`-split list with `!` negating, so such a filter would widen or invert the read.

### Changed

- `Engine.runs()` returns EXECUTIONS only. `WindmillEngine` asks the server to leave out the jobs
  it files under a runnable without running it (`NOT_EXECUTIONS`: lockfile resolutions, editor
  previews, a deploy hook) through a negated `job_kinds`, so a new execution kind is still
  counted. Before this, a runnable's history read through `runs()` could count a lockfile
  resolution as its latest run.
- The `Engine` protocol has four more members: an engine written against 0.8 no longer passes
  `isinstance(x, Engine)` until it adds them.

## [0.8.0]

### Added

- `platform_kit.watch.spec.WatchdogSpec` is a pack contribution (`pack_contracts.hooks.Contribution`):
  a `kind: str` field, appended and defaulted to `WATCHDOG_KIND` (`"watchdog"`, a host's own spec),
  and a `name` property returning the id. A pack hands a spec over by setting the kind its manifest
  declares (content's `content_probe`), and `platform_kit.packs` collects it keyed `(kind, id)`.
  Before this, the loader refused every contributed spec (no `kind`, no `name`). An empty `kind` is
  refused at construction.

## [0.7.0]

### Added

- `platform_kit.jobs` (stdlib), the job-engine port: frozen `ScheduleSpec`, `LiveSchedule` (the
  next queued firing and any pause the engine reports), `Run` (a closed state list: success,
  failure, canceled, skipped), `EngineBlind` (unreachable, auth, not_found, http, bad_response,
  truncated) and the `Engine` protocol: `schedules()`, `runs(since=, schedule=, top_level=)`,
  `result()`, `version()`. Unknown args are `None`, never `{}`; a naive datetime raises.
- `platform_kit.jobs.judge` (stdlib): `drift(declared, live)`, `silent(live, now, grace=)` and
  `prom_lines(live, silences, now, prefix=)`. Silence is read from the engine's queue (an enabled,
  unpaused schedule with no queued firing, or one older than `grace`, default 30 minutes), so a
  schedule gated to one weekday is not a false alarm and no cron parser is needed.
- `platform_kit.windmill.client` (stdlib): `WindmillEngine`, the port over Windmill's REST API
  (`schedules/list` merged with the queued scheduled firings, `jobs/completed/list`,
  `jobs_u/completed/get_result`, `/api/version`; query names from the server's OpenAPI). It runs on
  `urllib` so a bare source checkout can call it; Windmill's `wmill` client was not wrapped because
  it needs httpx, is untyped, raises a bare `Exception` for every failure and falls back to
  environment variables when handed an empty token. The token is read from an injected source on
  every request and never appears in an error. Conformance-read against the server's source at
  1.890 (row shapes, ordering, paging); of the four reads, `wmill` 1.891.0 wraps only
  `get_result` (the same path), so the listings follow the server, not the client. Every listing
  is read in one request of 10000 rows, never paged (each is ordered by a column that moves while
  it is read, with no tiebreak, so offset paging could skip a row), and is `truncated` when full.
  Top level on the queue is asked of the server (`has_null_parent`; a queue row carries no
  `parent_job`), and `is_flow_step` rows and re-queued running flows (`started_at` set) are
  skipped. The schedule listing carries neither `args` (unknown, `None`) nor `paused_until`, so a
  pause is read from `schedules/get/{path}` for each enabled schedule with no queued firing or one
  due at read time -- the only schedules a pause can exempt from `silent()`. The reader needs a
  workspace-wide token: a token scoped by schedule path gets a listing without its out-of-scope
  schedules, so `silent()` would read clean over a partial set. Runs are one per id. A
  redirect is never followed (a 3xx is `http`; the token never reaches another host), and an
  answer that is not HTTP (`http.client.HTTPException`) is `bad_response`, never a traceback.
- `platform_kit.windmill.tree` (`[windmill]`): `read_tree()`, the declared schedules of a
  `wmill sync` tree. An absent or empty tree raises `TreeError`.
- `platform_kit.testing.jobs`: `FakeEngine`, `World`, `sample_world()`, `raises()` and the
  `EngineConformance` mixin, run here against both the fake and `WindmillEngine`.
- `python -m platform_kit.windmill version|schedules|silent|drift`, with `--base-url`,
  `--workspace` and `--token-env NAME` or `--token-stdin`: 0 clean, 1 findings, 2 blind, and
  nothing on stdout when blind. `silent --prom PREFIX` prints the textfile. A workspace that lists
  no schedule is blind under `silent` unless `--allow-empty`; `--grace-min` is bounded (0 to a
  week); an unreadable tree file is blind; a crash is blind (2), never findings (1).
- The `windmill` extra: `pyyaml>=6.0.1`.

## [0.6.0]

### Added

- `platform_kit.daemon`, the run-loop kit for a long-running worker process. Every gate, clock,
  logger, liveness hook and event name is the caller's.
  - `daemon.heartbeat` (stdlib): `HeartbeatFile(path, min_interval_s=, on_beat=)`, the liveness file
    a healthcheck reads. `beat()` is throttled and never raises; a failed write and a failed hook
    are counted (`write_failures`, `hook_failures`) and the first of each is logged. `start_task()`
    spawns the async ticker on the RUNNING loop only (a ticker on a loop that never runs would never
    beat) and holds the task. `age_s(path)` and `python -m platform_kit.daemon.heartbeat PATH
    MAX_AGE_S` (0 fresh, 1 stale, 2 absent or unreadable) are the staleness check.
  - `daemon.requeue` (stdlib): `requeue_failed(pending, buffer, failed_keys, failed_items,
    max_items=)`, a failed write batch put back ahead of newer rows, the oldest dropped first and
    counted.
  - `daemon.loop` (`[daemon]`): `run_forever(run_once, gate=, secs_to_open=, log=, beat=)`, capped
    exponential backoff and a failure ceiling that raises the last failure, on tenacity. A shut
    gate does not forgive a failure streak. `beat` has no default: pass None only when the process
    proves its liveness another way.
  - `daemon.contention` (`[daemon]`): `retry_contention(fn, on_retry=, on_giveup=)`, a bounded
    full-jitter retry on the contention SQLSTATEs and the wire desync, the original exception
    re-raised on give-up; `RetryEvent`, `contention_wait()`. A raising hook is logged and ignored.
- `sqlkit.is_contention` / `sqlkit.is_wire_desync` (stdlib), with `CONTENTION_SQLSTATES` (55P03,
  40001, 40P01) and `WIRE_DESYNC_MARKERS`: the two error classes a new attempt can clear, read by
  duck typing so no driver is needed.
- The `daemon` extra: `tenacity>=9.0`.

## [0.5.2]

### Changed

- The `packs` extra pins pack-contracts 0.2.1 (`protocol_surface` reads inherited and class/static
  members), so a release built on platform-kit installs the same pack-contracts code under pip and uv.

### Fixed

- `typing.get_type_hints` raised `NameError` on four public dataclasses (`lanes.spec.LaneVocab`,
  `notify.local.LocalLedger`, `packs.Packs`, `plugins.Loaded`): a field annotation's import sat in a
  `TYPE_CHECKING` block. Each import is a runtime import again, so pydantic `TypeAdapter`, serialisers
  and `dataclasses` introspection read the annotations. No other change.

## [0.5.1]

### Added

- `Packs.pins`: each LOADED pack's further-contract pins (its manifest's `contracts`, parsed), by
  pack then contract id. The host's `contracts=` checks only the pins a pack wrote; a contract's own
  check reads `pins` to refuse a contribution of its kinds from a pack that pinned nothing
  (content-data's `contract.check`). Defaults to empty, so a `Packs(...)` built by hand still works.

## [0.5.0]

### Added

- `packs.survey` / `load_packs` take `contracts=` (id -> `ContractVersion`): the FURTHER contracts
  this host speaks (pack-contracts contract 1.1). Step `manifest` refuses a pack whose `contracts`
  pin the host does not satisfy, or whose id it does not speak, by name, in the report, the boot
  log and `list`. The default speaks none, so a pin fails closed until the host names its contract.
- `python -m platform_kit.packs list --speaks ID=MAJOR.MINOR` (an id named twice is a usage error).
- `packs.SurveyOptions`: `survey`'s keyword arguments but `pin`, as a TypedDict; `load_packs(*, pin, **options)`
  forwards them, so the two signatures are written once (callers are unchanged).
- `contracts=None` raises `TypeError`: `pack_contracts` reads `None` as "skip the pin check" (a tool
  with no host), and the loader is always a host.

### Changed

- The `[packs]` extra names `pack-contracts-v0.2.0` (contract 1.1); primitives-kit-v0.1.0 as before.

## [0.4.3]

### Added

- `testing.imports`: `walk_modules(package, skip=)` and `loaded_vendors(modules, vendors)`, the
  fresh-interpreter probe a package runs to prove its core imports no extra's vendor (standard
  library only, no extra). content-data's core-import test is its first caller.

## [0.4.2]

### Changed

- `requires-python` is `>=3.11` (was `>=3.12`), for a consumer pinned to a 3.11 interpreter. The
  only 3.12-only code was PEP 695 generic syntax in three places (`Registry`, `plugins.collect`, a
  test helper); they now declare a `TypeVar`. No behaviour or public signature changes. CI's new
  `py311` job installs the package (every extra but `sql` and `packs`, whose first-party
  dependencies require 3.12) on 3.11 and runs its suite, so newer syntax or a 3.12-only stdlib call
  fails that job. `test_purity`'s import probe reads `notify.ledger` instead of `budget`, the same
  `[sql]` check without primitives-kit.

## [0.4.1]

### Fixed

- `import platform_kit` from a source checkout with no installed distribution (a shell library
  running `python3 -S -P -m platform_kit.notify.cli shell` with the checkout on `PYTHONPATH`) no
  longer raises `PackageNotFoundError`: `__version__` resolves on first read through a module
  `__getattr__`, and reads `platform_kit.UNINSTALLED` (`"0+uninstalled"`, never a release number)
  when the metadata is absent. An installed package still reports its metadata version. Tests run
  the import and the notify `shell` command in a `-S -P` subprocess with only the source dir on the
  path, and the pre-fix `__init__` was reproduced failing the same way.

## [0.4.0]

### Added

- `platform_kit.notify.policy`, standard library only: THE reader of a push-quota policy file (a
  daily quota with a reserve, a per-publisher cap, a night window, three tiers, the send-ledger
  layout). `parse()` validates the union of every reader's refusals (every name that becomes a path
  is one segment, the account path is one safe absolute URL path, counts are at most one day's
  quota, the night window wraps midnight; `strict_night=True` for a 0..23 reader); `NtfyPolicy`
  answers `decide()` (cap -> night defer -> reserve -> push; a blind quota probe fails open, a hold
  with nowhere to land pushes), `wants_probe()`, `replay_budget()`, `ledger_rel()` and
  `sent_today()` (None when the ledger cannot be read, never zero). `check_pin()` / `sha256_lf()`
  hold a shared cases file's `policy_sha256` to the policy's LF-folded bytes; `run_case()`,
  `case_failures()` and `case_rows()` run those cases here and flatten them for a shell test;
  `shell_lines()` renders `_ENP_<NAME>='<v>'` lines for a shell library to eval.
- `platform_kit.notify.publishers`, standard library only: the declared sender registry (`Sender`:
  route, mode, the ledger publisher names it owns; an `uncounted` sender only with `owed`, a
  `counted` one only with `counted_by`), `policy_findings()` (every exemption in the policy names a
  declared publisher) and `uncounted()`.
- `platform_kit.notify.alertmanager` (new extra `[alertmanager]`: PyYAML, imported only when a file
  is judged): `am_night_findings()` holds an Alertmanager config's night mute to the policy's night
  window minute by minute, and routes synthetic p1 / p2 / unlabelled alerts (plus every label value
  the tree routes on) through the tree the way Alertmanager does, so a mute no alert lands on fails.
  `landing_routes()` and `PROBES` are public.
- `platform-kit-notify` (console script; also `python -m platform_kit.notify.cli`), standard library
  only: `shell [POLICY]`, `rows CASES`, `check-pin POLICY CASES`, `check-copy FILE [POLICY]` (FILE compared with itself is BLIND, exit 2),
  `am-night ALERTMANAGER_YML [--policy] [--interval]`, `senders [--registry] [--policy]`. Exit 0
  clean, 1 findings, 2 BLIND (unreadable or invalid input, nothing configured, the missing extra);
  a usage error is 2, never 1.
- `platform_kit.notify` re-exports `NtfyPolicy`, `TierRule`, `Sender`, `POLICY_ENV` and
  `REGISTRY_ENV`.

### Notes

- The package ships NO policy, cases file or registry: they are the consumer's data. A reader takes
  a path, else `$PLATFORM_KIT_NOTIFY_POLICY` / `$PLATFORM_KIT_NOTIFY_PUBLISHERS`; neither is a
  `ValueError` (the CLI's exit 2), never a packaged default. The CLI's `path` subcommand of the
  earlier home of this code is gone with the packaged files, and `check-copy` compares FILE with
  POLICY (or the env var's file), refusing as BLIND a FILE that IS that file.
- `tests/test_purity.py` gains `LAZY_EXTRA_EDGES`: the stdlib CLI may reach `notify.alertmanager`
  inside a function only (an import-time reach is still an offence, proven both ways).
- Names the same sibling tags as 0.3.0 (pack-contracts-v0.1.0, primitives-kit-v0.1.0).

## [0.3.0]

### Added

- `platform_kit.lanes`: an ingest lane as a DECLARATION, standard library only. `LaneSpec` checks
  its own shape on construction (snake_case ids, `schema.table` names, a freshness column on one of
  its own tables, the `freshness_where` predicate alphabet, `due_h` > `cadence_h`, a retired lane
  that nothing runs); `LaneVocab` holds the consumer's estate names (homes and their daemons,
  timers, decision inputs, UI surfaces), and an empty list refuses every reference to it;
  `LaneRegistry` checks each spec against the vocabulary on registration, refuses a clock nobody
  registered and a judged lane with no run ledger, and answers `blast_radius()`,
  `sources_of_table()`, `declared_tables()` and `judged_lanes()`.
- `platform_kit.lanes.freshness`: the output-age verdict over a closed state list (`ok`, `STALE`,
  `STOPPED`, `NEVER_RAN`, `idle`, `paused`, `held`, `HELD_LONG`, `abstaining`, `unknown`), with
  `judge(spec, Observation, now=)` as the one entry point. Ages count on the lane's own clock: the
  `Clock` protocol (`name`, `hours(start, end) -> float | None`), `register_clock()` /
  `get_clock()`, the built-in `WALL` clock. A clock that cannot count a span makes the lane
  `unknown`, never a fall back to wall hours. The package holds no calendar.
- `platform_kit.lanes.gate.SourceGate`: is a lane switched off, or is its input absent. Both reads
  are injected; an unreadable switch table reads as nothing disabled, with a warning, an
  `on_degraded` hook and a rollback of the caller's session; `input_absent()` goes through `judge`
  and never raises.
- `platform_kit.lanes.land.land_and_promote` and `platform_kit.lanes.destination.nolock_postgres`
  (new extra `[dlt]`: `dlt[postgres]`, `structlog`): land a dlt resource into a raw dataset and
  promote exactly that load's rows in one transaction on dlt's own client, with an explicit schema
  contract (columns and data types freeze by default), `EmptyLanding` / `PromoteMismatch` for a
  zero-row run, and an opt-in `Heartbeat` table beaten in the promote's transaction. The postgres
  destination deletes instead of truncating staging tables (ROW EXCLUSIVE, not ACCESS EXCLUSIVE).
- `platform_kit.windmill`: shipped Windmill step templates, standard library only. The
  `post_admin_run` step (POST an idempotent admin-run endpoint; the service URL is required, the
  key variable is required whenever a key is sent, a missing one sends nothing); `names()`,
  `render(name, script_path)`, `copy(name, root, script_path, check=)`, and
  `python -m platform_kit.windmill list | copy NAME ROOT SCRIPT_PATH [--check]` (exit 1 = the
  tree's copy drifted from the shipped template, 2 = bad input).

### Notes

- Names the same sibling tags as 0.2.1 (pack-contracts-v0.1.0, primitives-kit-v0.1.0).

## [0.2.1]

### Fixed

- `Packs.series()` labels an unread version or origin `-` (`packs.UNKNOWN`, also the `list` table's
  cell), never `""`. Prometheus treats an empty label value as an ABSENT label, so a failed pack's
  `pack_status` row lost its `version` and `origin` labels instead of saying they were unknown.

### Added

- `packs.UNKNOWN` (`"-"`), the label value for an unread version or origin. An addition in a patch
  release, permitted while the version is 0.x; nothing else in the public surface moved.

### Notes

- Names the same sibling tags as 0.2.0 (pack-contracts-v0.1.0, primitives-kit-v0.1.0), whose
  installed code is unchanged at this commit. The repository's release gate now checks that, on
  every PR and on the tag push (root README, "Consuming several packages").

## [0.2.0]

### Added

- `platform_kit.packs` (extra `[packs]`: pluggy and pack-contracts 0.1.0 by its release tag): the
  pack loader. `load_packs(pin=, host_provides=)` reads every installed manifest without importing
  the pack, applies the allow-list (`pin_from_env(prefix)` reads `<PREFIX>_LOAD_PACKS`: unset =
  every installed pack, `""` = none, `"a,b"` = exactly those), refuses a key two packs provide and
  a need nobody provides from the manifests alone, imports through `plugins.load`, collects
  `register_contributions` per pack and holds the registered keys equal to the manifest's
  `provides`. Every pack ends `loaded`, `excluded`, `failed` (with the step and the reason) or
  `held`; one `pack_status` log line each, `Packs.series()` for an exporter, and `PackLoadError`
  (carrying the report) when any pack failed. `survey()` is the same run without the raise, and
  `python -m platform_kit.packs list` prints it (exit 1 on a failure): the list-packs surface.
- `docs/packs.md`: the design record of the pack loader; `docs/plugins.md`, `docs/rate-budget.md`,
  `docs/config.md`: the design records of three more planes (reasons, invariants, ruled-out
  options). The purity scan now reads `docs/` too.

### Changed

- `plugins.collect` calls each hookimpl with only the arguments it names, filling the hookspec's
  defaults (`HookSpec.kwargdefaults`), as pluggy's own hook caller does since 1.7. A hookspec that
  gains a defaulted parameter in a minor contract version now reaches an implementation that names
  it. One that names an argument `collect` cannot pass, or does not take `register` (it could
  contribute nothing), is refused at stage `hook`.
- The consumer-name scan moved out of `tests/test_purity.py` to the workspace's
  `tests/test_no_consumer_knowledge.py`, which runs the same deny-list over every package
  (test-only; nothing shipped changes).

## [0.1.1]

### Security

- `[sql]` names primitives-kit by a direct reference to its release tag
  (`primitives-kit @ git+https://github.com/mjdevaccount/groundwork@primitives-kit-v0.1.0#subdirectory=packages/primitives-kit`),
  not by bare name. Neither name is on PyPI, so a pip install (or `uv --no-sources`) of 0.1.0's
  `[sql]` asked the index for `primitives-kit`, and whoever registered that name would have got code
  into the install. Inside the workspace the root `[tool.uv.sources]` still resolves it to the
  member on disk. The workspace test `tests/test_internal_deps.py` fails CI on a bare internal name
  (or a ref to another package's tag or directory, a version newer than the member on disk, a
  dynamic requirement list, a bare name in `[build-system]`), and CI's build job resolves each
  built wheel with every extra from its metadata alone, so a ref to a tag that is not pushed fails.
- README: install from `platform-kit-v0.1.1`; the uv example no longer pins primitives-kit beside
  it (two URLs for one package), and says when `override-dependencies` is the fix.

## [0.1.0]

### Added

- The general service planes, each behind the extra it needs: `registry`, `stamp`, `sqlkit`,
  `notify` and `watch` (standard library only); `budget`, `notify.ledger` and `watch.state`
  (`[sql]`); `config` (`[config]`); `service` (`[service]`); `plugins` and
  `testing.plugin_conformance` (`[plugins]`).
- `budget.BudgetExhausted` / `BudgetUnavailable` join primitives-kit's budget error tree, so
  catching `primitives_kit.BudgetError` catches a `PgWindowBudget` refusal.
- `notify.TIERS` and `notify.ClockBlind` are defined in `notify.types`: the push path needs no
  policy module of the consumer's.
- `tests/test_purity.py`: each module imports only its extra's declared dependencies, the
  distribution declares exactly those, and no file names a consumer (a hashed deny-list, emails,
  non-documentation IPv4 addresses), each rule proven to fire.
