"""What the research mirror copies, and how each SQLite value becomes a Postgres one. Pure: no I/O.

Two modes (`MirrorSpec.mode`):

* "watermark": incremental, append-only sources. The watermark column must be MONOTONIC in the
  source -- `id` for autoincrement tables, `fetched_at` for events (assigned at insert, never
  back-dated). A cycle costs the delta.
* "full": read every row and RECONCILE (upsert all, then delete what SQLite no longer has).
  Required for the knowledge corpus, which is NOT append-only: a re-ingest of the same URL rewrites
  `docs` in place and can emit FEWER chunks than before. Under a watermark those superseded chunk
  rows were unreachable (their ids sat below the watermark) and the mirror kept serving replaced text.
  A mirror that cannot shrink is not a mirror. Affordable because knowledge.db is under 1MB; do NOT
  extend it to events/score_log, where it would re-read tens of thousands of rows every cycle.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Convert = Callable[[Any], Any]


def ts(v: Any) -> dt.datetime | None:
    """SQLite stores time three ways here: epoch ints, ISO strings, and NULL. Normalise to aware
    UTC. A value that cannot be parsed is NOT dated 'now' -- it goes in as NULL, because an invented
    timestamp is worse than a missing one for anything that later filters on it."""
    if v is None or v == "":
        return None
    if isinstance(v, int | float):
        return dt.datetime.fromtimestamp(v, dt.UTC)
    try:
        parsed = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def js(v: Any) -> str | None:
    """TEXT holding a JSON array -> jsonb text. A non-JSON legacy value is kept as a one-element
    array rather than dropped, so nothing is lost in translation."""
    if v is None or v == "":
        return None
    if isinstance(v, list | dict):
        return json.dumps(v)
    try:
        json.loads(v)
    except (ValueError, TypeError):
        return json.dumps([str(v)])
    return str(v)


def as_bool(v: Any) -> bool | None:
    return None if v is None else bool(v)


def wm_key(v: Any) -> tuple[int, float | str]:
    """Sort key for watermark comparison.

    The watermark round-trips through a TEXT column, so a naive str() comparison sorts ids
    LEXICOGRAPHICALLY: max('1'..'4580') is '999'. Observed exactly that on the second live cycle
    (2026-08): it re-synced 3581 rows and would have kept re-syncing them forever, harmless only
    because every write is an idempotent upsert -- which is why it could have gone unnoticed.
    Numeric watermarks compare numerically; ISO timestamps (events.fetched_at) are already correct
    lexicographically and stay in the text bucket. The leading 0/1 keeps the kinds apart."""
    try:
        return (0, float(v))
    except (TypeError, ValueError):
        return (1, str(v))


@dataclass(frozen=True)
class Column:
    target: str
    source: str
    convert: Convert | None = None


@dataclass(frozen=True)
class MirrorSpec:
    target: str  # schema-qualified Postgres table
    sqlite_file: str  # file under the data dir
    source_table: str
    pk: str  # single column (full mode needs one)
    watermark_col: str | None  # None in full mode
    columns: tuple[Column, ...]
    mode: Literal["watermark", "full"]

    @property
    def target_columns(self) -> tuple[str, ...]:
        return tuple(c.target for c in self.columns)

    @property
    def source_columns(self) -> tuple[str, ...]:
        return tuple(c.source for c in self.columns)

    def payload(self, rows: Iterable[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
        """Each source row as the target tuple, converted column by column."""
        return [tuple(c.convert(r[c.source]) if c.convert else r[c.source] for c in self.columns) for r in rows]

    def advance(self, rows: Iterable[Mapping[str, Any]], watermark: str | None) -> str | None:
        """The new watermark: the greatest watermark-column value seen (by `wm_key`), as text."""
        if not self.watermark_col:
            return watermark
        out = watermark
        for r in rows:
            raw = r[self.watermark_col]
            if raw is not None and (out is None or wm_key(raw) > wm_key(out)):
                out = str(raw)
        return out

    def keep_ids(self, payload: Sequence[tuple[Any, ...]]) -> list[Any]:
        """The primary keys a full-mode reconcile keeps."""
        if self.mode != "full":
            raise ValueError(f"{self.target}: keep_ids is a full-mode reconcile")
        i = self.target_columns.index(self.pk)
        return [row[i] for row in payload]


#: Most rows one watermark table copies per cycle (was env RESEARCH_SYNC_BATCH, never set).
BATCH_ROWS = 5000


def _cols(*spec: tuple[str, Convert | None] | str) -> tuple[Column, ...]:
    """Same-named columns; a (name, converter) pair where the value needs converting."""
    return tuple(Column(s, s) if isinstance(s, str) else Column(s[0], s[0], s[1]) for s in spec)


SPECS: tuple[MirrorSpec, ...] = (
    MirrorSpec(
        "research.answers",
        "memory.db",
        "research",
        "id",
        "id",
        _cols(("id", int), ("ts", ts), "model", "question", "answer", ("sources", js)),
        "watermark",
    ),
    # docs BEFORE chunks: the reconcile delete on docs cascades to chunks (chunks.doc_id REFERENCES
    # docs ON DELETE CASCADE), and the chunks pass that follows re-establishes the surviving set.
    MirrorSpec(
        "research.docs",
        "knowledge.db",
        "docs",
        "id",
        None,
        _cols(("id", int), "url", "title", "tags", "content_hash", ("fetched_at", ts), "chunk_count"),
        "full",
    ),
    MirrorSpec(
        "research.chunks",
        "knowledge.db",
        "chunks",
        "id",
        None,
        _cols(("id", int), ("doc_id", int), "seq", "text"),
        "full",
    ),
    MirrorSpec(
        "research.events",
        "signal.db",
        "events",
        "event_id",
        "fetched_at",
        _cols(
            "event_id",
            "source",
            "source_url",
            "event_class",
            "headline",
            "body",
            ("tickers", js),
            ("item_codes", js),
            ("published_at", ts),
            ("fetched_at", ts),
            "status",
            "dedup_cluster_id",
            "raw_guid",
        ),
        "watermark",
    ),
    # The SEARCH LEDGER -- every metered call that leaves the host (search / fetch / quote /
    # evidence). Append-only by construction, the highest-volume table: an id watermark, never full.
    MirrorSpec(
        "research.search_calls",
        "ledger.db",
        "search_calls",
        "id",
        "id",
        _cols(
            ("id", int),
            ("ts", ts),
            "caller",
            "kind",
            "lane",
            "provider",
            "query_hash",
            "url_host",
            "n_results",
            "engines",
            "latency_ms",
            "bytes",
            ("cache_hit", as_bool),
            "error",
        ),
        "watermark",
    ),
    MirrorSpec(
        "research.score_log",
        "signal.db",
        "score_log",
        "id",
        "id",
        _cols(
            ("id", int),
            "event_id",
            ("scored_at", ts),
            "ticker",
            "materiality",
            "confidence",
            "direction",
            "event_type",
            "horizon",
            "model",
            "abnormal_return",
            "realized_return",
            ("outcome_at", ts),
        ),
        "watermark",
    ),
    # A store whose producer has stopped is NOT mirrored: copying a frozen file publishes tables that
    # read as live with last_error NULL. Add a spec only beside a producer that runs.
)
