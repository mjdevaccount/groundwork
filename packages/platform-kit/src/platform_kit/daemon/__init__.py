"""platform_kit.daemon -- the run-loop kit for a long-running worker process.

    heartbeat   HeartbeatFile: the liveness file a supervisor's healthcheck reads, throttled, never
                raising, with an injected per-write hook (a scraped gauge); `age_s()` and
                `python -m platform_kit.daemon.heartbeat PATH MAX_AGE_S`, the staleness check (stdlib)
    requeue     requeue_failed: put a failed write batch back for the next flush, bounded, oldest
                dropped first and counted (stdlib)
    lock        single_daemon_lock: one process per role on a session advisory lock over the caller's
                direct connection; LockHeld names the holder, a dead or silent connection is LockLost (stdlib)
    gauges      Gauge / Total value types, LabelCounter (a counter over a closed label set) and
                Increments (a running total turned into the increment a shared counter row is added
                by, so a restart is never invisible); shape_error / split_renderable; render_rows, the
                text exposition with a derived per-daemon age and a counted render error (stdlib)
    gauge_store the store's statements for a caller-named table in either bind style, and GaugeStore /
                AsyncGaugeStore over a caller's executor (a sync `(sql, params) -> rows` callable or
                an async one): upsert, counter add, retire, prune, read (stdlib, no driver)
    gauge_publish GaugePublisher: one process's writes -- counters as increments, the re-vouch that
                keeps a quiet series from aging into the prune, one bad series costing only itself,
                publish() from any thread, read_render() where an unreadable table is one counted
                error, prune() whose "could not run" is None (stdlib); gauge_session adapts an async
                SQLAlchemy session (extra `[sql]`)
    cadence     every (the async cadence loop; Next.AGAIN / Next.STOP), coalesced (the wake-driven
                loop: a burst of wakes is one run), WakeFanout (per-key wake events, one per consumer
                loop), EventLog (stdlib)
    producers   SharedProducers: a compute-once cache of live values, one self-retiring background
                task per key, build failures and empty builds counted (stdlib)
    loop_lag    LoopLagMonitor: how late the event loop runs callbacks (last, rolling max, stalls counted)
                and a watcher thread that captures the loop's stack while it is held; LagSnapshot,
                Stall, LagTrackingMiddleware (pure ASGI, names the request in flight) (stdlib)
    wake        pg_listen_forever / nats_wake_forever: a reconnecting LISTEN or NATS subscription
                whose only job is to wake something; the connection factory is the caller's (extra
                `[daemon]`, tenacity)
    publish     ThreadedPublisher: a sync-callable side publisher on its own loop thread, a bounded
                queue, drop-on-full counted, never blocking or raising; the connection factory is
                the caller's (extra `[daemon]`)
    loop        run_forever: a work loop behind an injected open/closed gate, capped exponential
                backoff, a failure ceiling that RAISES (extra `[daemon]`, tenacity)
    contention  retry_contention: a bounded full-jitter retry of a write on the lock/serialization
                class and the wire-desync class only, read by `platform_kit.sqlkit` (extra `[daemon]`)

Importing this package imports nothing optional; `loop`, `contention`, `wake` and `publish` need
`platform-kit[daemon]`, and `gauge_session` needs `platform-kit[sql]`.
The gate, the clock, the logger, the liveness hook and every event name are the caller's.
"""
