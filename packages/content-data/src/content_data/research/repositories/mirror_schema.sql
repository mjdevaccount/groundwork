-- research.* -- the queryable, backed-up MIRROR of the research stores' SQLite files.
--
-- Idempotent DDL the mirror applies once per process (mirror_repo.ensure_schema), shipped in this
-- package: the mirror's database is the consumer's to choose and is usually not one its own
-- migrations build. Edit it only additively (IF NOT EXISTS), because every boot re-runs it.
--
-- A mirror, not a port: SQLite stays the system of record and this is derived, ONE-WAY. Nothing
-- writes back, so there is no dual-write and no split-brain to reconcile. What it buys is
-- durability (the SQLite files sit outside the database's backups) and discoverability (SQL
-- readers can see the corpus).
--
-- The FTS5 shadow tables do NOT come across. SQLite needed a separate physical table per index
-- (the signal full-text store is a whole extra file maintained incrementally with its own
-- watermark); Postgres does it with a generated tsvector column plus a GIN index.

CREATE SCHEMA IF NOT EXISTS research;

-- ---- research answers (memory.db) ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS research.answers (
    id          bigint PRIMARY KEY,          -- SQLite rowid; the sync watermark
    ts          timestamptz NOT NULL,        -- was epoch INTEGER
    model       text,
    question    text,
    answer      text,
    sources     jsonb,                       -- was a TEXT blob
    fts         tsvector GENERATED ALWAYS AS
                (to_tsvector('english', coalesce(question,'') || ' ' || coalesce(answer,''))) STORED
);
CREATE INDEX IF NOT EXISTS answers_fts_idx  ON research.answers USING gin (fts);
CREATE INDEX IF NOT EXISTS answers_ts_idx   ON research.answers (ts DESC);

-- ---- knowledge corpus (knowledge.db) ----- -------------------------------------------------
CREATE TABLE IF NOT EXISTS research.docs (
    id           bigint PRIMARY KEY,
    url          text UNIQUE NOT NULL,
    title        text,
    tags         text,
    content_hash text,
    fetched_at   timestamptz,
    chunk_count  integer
);
CREATE TABLE IF NOT EXISTS research.chunks (
    id      bigint PRIMARY KEY,
    doc_id  bigint NOT NULL REFERENCES research.docs(id) ON DELETE CASCADE,
    seq     integer,
    text    text,
    fts     tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(text,''))) STORED
);
CREATE INDEX IF NOT EXISTS chunks_fts_idx ON research.chunks USING gin (fts);
CREATE INDEX IF NOT EXISTS chunks_doc_idx ON research.chunks (doc_id, seq);

-- ---- signal events (signal.db) ------------------------------------------------------------
-- signals-fts.db has no counterpart here BY DESIGN — `fts` below replaces that entire file.
CREATE TABLE IF NOT EXISTS research.events (
    event_id         text PRIMARY KEY,
    source           text NOT NULL,
    source_url       text,
    event_class      text,
    headline         text,
    body             text,
    tickers          jsonb,                  -- was a JSON-in-TEXT array
    item_codes       jsonb,
    published_at     timestamptz,
    fetched_at       timestamptz NOT NULL,   -- the sync watermark
    status           text NOT NULL DEFAULT 'new',
    dedup_cluster_id text,
    raw_guid         text,
    fts              tsvector GENERATED ALWAYS AS
                     (to_tsvector('english', coalesce(headline,'') || ' ' || coalesce(body,''))) STORED
);
CREATE INDEX IF NOT EXISTS events_fts_idx       ON research.events USING gin (fts);
CREATE INDEX IF NOT EXISTS events_fetched_idx   ON research.events (fetched_at DESC);
CREATE INDEX IF NOT EXISTS events_tickers_idx   ON research.events USING gin (tickers);
CREATE INDEX IF NOT EXISTS events_class_idx     ON research.events (event_class, published_at DESC);

CREATE TABLE IF NOT EXISTS research.score_log (
    id              bigint PRIMARY KEY,
    event_id        text NOT NULL,
    scored_at       timestamptz NOT NULL,
    ticker          text,
    materiality     integer,
    confidence      integer,
    direction       text,
    event_type      text,
    horizon         text,
    model           text,
    abnormal_return double precision,
    realized_return double precision,
    outcome_at      timestamptz
);
CREATE INDEX IF NOT EXISTS score_log_event_idx ON research.score_log (event_id);


-- ---- the search ledger (ledger.db) --------------------------------------------------------
-- Every metered call that LEAVES the host: searches, page fetches and quotes.
--
-- The QUERY TEXT IS NOT HERE, only a hash. Volume, provider mix, latency and error rate answer
-- the question that was actually asked; a durable, backed-up record of every question the host has
-- ever been asked is a different and much larger promise, and one nobody asked for.
CREATE TABLE IF NOT EXISTS research.search_calls (
    id         bigint PRIMARY KEY,        -- SQLite rowid; the sync watermark
    ts         timestamptz NOT NULL,
    caller     text,
    kind       text NOT NULL,             -- search | fetch | quote
    lane       text,                      -- search category, fetch tier, or quote symbol
    provider   text NOT NULL,             -- the provider the call went to
    query_hash text,                      -- sha256[:16]; NEVER the query
    url_host   text,
    n_results  integer,
    engines    text,
    latency_ms integer,
    bytes      bigint,
    cache_hit  boolean NOT NULL DEFAULT false,
    error      text
);
CREATE INDEX IF NOT EXISTS search_calls_ts_idx   ON research.search_calls (ts DESC);
CREATE INDEX IF NOT EXISTS search_calls_kind_idx ON research.search_calls (kind, ts DESC);
-- Partial: the error lane is small and is the one queried under pressure.
CREATE INDEX IF NOT EXISTS search_calls_err_idx  ON research.search_calls (ts DESC)
    WHERE error IS NOT NULL;

COMMENT ON COLUMN research.search_calls.cache_hit IS
    'True when served from an in-process cache — no packet left the host. Counted, not skipped: '
    'a cache that absorbs a burst is part of the honest usage answer.';

-- ---- sync bookkeeping ---------------------------------------------------------------------
-- Watermark per source table, so a run costs the DELTA rather than 26k upserts. Also the honest
-- freshness signal: a mirror whose last_run is old is STALE, and a reader must be able to see
-- that rather than assume the absence of new rows means the world was quiet.
CREATE TABLE IF NOT EXISTS research.sync_state (
    table_name  text PRIMARY KEY,
    watermark   text,                        -- id or ISO timestamp, per table
    rows_synced bigint NOT NULL DEFAULT 0,
    last_run    timestamptz NOT NULL DEFAULT now(),
    last_error  text
);

COMMENT ON SCHEMA research IS
    'One-way MIRROR of the research stack SQLite stores (system of record = /srv/edge/research). '
    'Derived data: nothing writes back. Freshness in research.sync_state.';
