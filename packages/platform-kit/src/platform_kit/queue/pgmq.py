"""pgmq: message operations and every queue's health, on the caller's session (extra `[sql]`).

    PgmqQueue(session)          send / send_delayed / read / delete / archive / set_vt / depth
    queue_metrics(session, ...) one row per queue from `pgmq.metrics_all()`, plus a recent
                                dead-letter count when the caller names a counter function
    QueueMetrics                that row, frozen
    queue_status(depth, ...)    that row as ok / warn / down against `QueueThresholds`
    dead_letter_ddl(name)       the statements creating the counter `queue_metrics` reads (a migration, a test)

THE SESSION IS THE CALLER'S and nothing here commits. That is the point: a handler that deletes a
message and sends the next stage's message on ONE session gets the transactional outbox for free
(the next stage is enqueued if and only if this one commits). No LISTEN/NOTIFY and no client-side
prepared statements of its own, so it works behind a transaction-pooling proxy.

EVERY BIND IS CAST. pgmq overloads `send` (an integer delay or a timestamptz) and `set_vt` (integer
seconds or a timestamptz), so an untyped bind is an `AmbiguousFunctionError` at runtime, never at
import. The queue name is cast too (cheap, and it keeps every statement one shape).

QUEUE NAMES ARE ARGUMENTS. The library creates no queue and names none; pgmq itself validates the
name (its tables are `pgmq.q_<name>` / `pgmq.a_<name>`).

HEALTH IS QUEUE-AGNOSTIC: `queue_metrics` reads pgmq's own `metrics_all()`, so a queue is tracked
the moment it exists, with no per-queue wiring. pgmq keeps no dead-letter count; an archived
message is the dead letter (a consumer that gives up archives), so the RECENT count comes from a
set-returning function `fn(p_window interval) -> TABLE(queue_name text, recent_dead bigint)` that
the caller names. `dead_letter_ddl()` returns one: it loops `pgmq.list_queues()`, so a queue created
later is counted without a new grant. With no function named, `dead_letter` is None (unknown), never 0.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "DEAD_LETTER_WINDOW",
    "PgmqQueue",
    "QueueMetrics",
    "QueueThresholds",
    "dead_letter_ddl",
    "queue_metrics",
    "queue_status",
]

#: The default look-back for the recent dead-letter count. A LIFETIME count would pin a badge to
#: "warn" forever off one ancient failure; a window lets a fixed queue read clean again.
DEAD_LETTER_WINDOW = dt.timedelta(hours=48)


class PgmqQueue:
    """Every message operation, on one session the caller owns."""

    def __init__(self, session: Any) -> None:
        self._session = session

    async def _rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        res = await self._session.execute(text(sql), params)
        return [dict(r._mapping) for r in res]

    async def _scalar(self, sql: str, **params: Any) -> Any:
        res = await self._session.execute(text(sql), params)
        return res.scalar()

    async def _exec(self, sql: str, **params: Any) -> None:
        await self._session.execute(text(sql), params)

    async def send(self, queue: str, payload: Mapping[str, Any]) -> int:
        """Enqueue a JSON message; its msg_id. Inside the handler's transaction this is the outbox."""
        msg_id: int = await self._scalar(
            "SELECT pgmq.send(CAST(:q AS text), CAST(:m AS jsonb))",
            q=queue,
            m=json.dumps(dict(payload)),
        )
        return msg_id

    async def send_delayed(self, queue: str, payload: Mapping[str, Any], delay_s: int) -> int:
        """Enqueue, invisible for `delay_s` seconds (scheduled or soft-gated work); its msg_id."""
        msg_id: int = await self._scalar(
            "SELECT pgmq.send(CAST(:q AS text), CAST(:m AS jsonb), CAST(:d AS integer))",
            q=queue,
            m=json.dumps(dict(payload)),
            d=delay_s,
        )
        return msg_id

    async def read(self, queue: str, *, vt: int = 60, qty: int = 1) -> list[dict[str, Any]]:
        """Claim up to `qty` messages, invisible for `vt` seconds. Each row: `msg_id`, `read_ct`
        (delivery attempts, what a consumer dead-letters on) and `message` (the JSON payload)."""
        return await self._rows(
            "SELECT msg_id, read_ct, message "
            "FROM pgmq.read(CAST(:q AS text), CAST(:vt AS integer), CAST(:qty AS integer))",
            q=queue,
            vt=vt,
            qty=qty,
        )

    async def delete(self, queue: str, msg_id: int) -> None:
        """Ack: remove a handled message."""
        await self._exec("SELECT pgmq.delete(CAST(:q AS text), CAST(:i AS bigint))", q=queue, i=msg_id)

    async def archive(self, queue: str, msg_id: int) -> None:
        """Give up on a message (or keep its history): move it to the queue's archive table. This is
        the dead letter `queue_metrics` counts."""
        await self._exec("SELECT pgmq.archive(CAST(:q AS text), CAST(:i AS bigint))", q=queue, i=msg_id)

    async def set_vt(self, queue: str, msg_id: int, vt_seconds: int) -> None:
        """Defer redelivery by `vt_seconds` (a transient failure or backpressure; not a delete)."""
        await self._exec(
            "SELECT pgmq.set_vt(CAST(:q AS text), CAST(:i AS bigint), CAST(:vt AS integer))",
            q=queue,
            i=msg_id,
            vt=vt_seconds,
        )

    async def depth(self, queue: str) -> int:
        """Unconsumed messages on `queue` (`pgmq.metrics(queue).queue_length`). A queue that does not
        exist raises (pgmq's own error); a statement that answers no row raises LookupError, because
        a depth nobody read is not an empty queue."""
        value = await self._scalar("SELECT queue_length FROM pgmq.metrics(CAST(:q AS text))", q=queue)
        if value is None:
            raise LookupError(f"pgmq.metrics answered no queue_length for {queue!r}")
        return int(value)


@dataclass(frozen=True)
class QueueMetrics:
    """One queue's health inputs. `depth` and `total` are counts; the ages are None on an empty
    queue; `dead_letter` is the recent archive count, None when no counter function was named."""

    queue_name: str
    depth: int
    total: int
    oldest_age_s: int | None
    newest_age_s: int | None
    dead_letter: int | None


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


async def queue_metrics(
    session: Any,
    *,
    dead_letter_fn: str | None = None,
    dead_letter_window: dt.timedelta = DEAD_LETTER_WINDOW,
) -> list[QueueMetrics]:
    """Every pgmq queue's metrics in ONE round trip, ordered by name.

    `dead_letter_fn` is a lower-case `schema.function` with the `dead_letter_ddl()` contract
    (validated: it is interpolated). Named, each queue's `dead_letter` is its archive count inside
    `dead_letter_window` (a queue the function does not list counts 0: it loops every queue, so
    missing means it has never archived). Not named, `dead_letter` is None."""
    if dead_letter_fn is None:
        res = await session.execute(
            text(
                "SELECT m.queue_name, m.queue_length, m.total_messages, m.oldest_msg_age_sec, "
                "m.newest_msg_age_sec, NULL::bigint AS dead_letter "
                "FROM pgmq.metrics_all() m ORDER BY m.queue_name"
            )
        )
    else:
        fn = qualified(dead_letter_fn, "dead-letter function")
        res = await session.execute(
            text(
                "SELECT m.queue_name, m.queue_length, m.total_messages, m.oldest_msg_age_sec, "
                "m.newest_msg_age_sec, GREATEST(COALESCE(d.recent_dead, 0), 0)::bigint AS dead_letter "
                f"FROM pgmq.metrics_all() m LEFT JOIN {fn}(CAST(:w AS interval)) d "
                "ON d.queue_name = m.queue_name ORDER BY m.queue_name"
            ),
            {"w": dead_letter_window},
        )
    out = []
    for r in res:
        m = r._mapping
        out.append(
            QueueMetrics(
                queue_name=str(m["queue_name"]),
                depth=int(m["queue_length"]),
                total=int(m["total_messages"]),
                oldest_age_s=_optional_int(m["oldest_msg_age_sec"]),
                newest_age_s=_optional_int(m["newest_msg_age_sec"]),
                dead_letter=_optional_int(m["dead_letter"]),
            )
        )
    return out


@dataclass(frozen=True)
class QueueThresholds:
    """When a queue is `warn` and when `down`: by depth (messages unconsumed) and by the age of the
    oldest one (head-of-line latency: is the consumer keeping up, is its backend alive)."""

    depth_warn: int = 50
    depth_down: int = 500
    age_warn_s: int = 30 * 60
    age_down_s: int = 2 * 60 * 60

    def __post_init__(self) -> None:
        if not 0 < self.depth_warn <= self.depth_down or not 0 < self.age_warn_s <= self.age_down_s:
            raise ValueError(f"QueueThresholds: need 0 < warn <= down for depth and age, got {self}")


def queue_status(
    depth: int | None,
    oldest_age_s: int | None,
    dead_letter: int | None,
    thresholds: QueueThresholds | None = None,
) -> str:
    """`down` | `warn` | `ok`. A depth that could not be read (None) is `down`: the queue's own
    metrics did not answer. An empty queue's age is None and counts as zero. Any RECENT dead letter
    is at least `warn` (a consumer gave up on a message); an unknown count (None) adds nothing.
    `thresholds` None is `QueueThresholds()`."""
    t = thresholds or QueueThresholds()
    if depth is None:
        return "down"
    age = oldest_age_s or 0
    if depth >= t.depth_down or age >= t.age_down_s:
        return "down"
    if depth >= t.depth_warn or age >= t.age_warn_s or (dead_letter or 0) > 0:
        return "warn"
    return "ok"


def dead_letter_ddl(
    name: str, *, security_definer: bool = False, default_window: dt.timedelta = DEAD_LETTER_WINDOW
) -> list[str]:
    """The statements that create the counter `queue_metrics(dead_letter_fn=name)` reads, in order.

    The window argument carries a DEFAULT (`default_window`), so a no-argument call answers too and
    `CREATE OR REPLACE` over a counter that already has a default succeeds (Postgres refuses to
    remove one). `security_definer=True` runs it as its owner with a pinned search_path, so a
    read-only role (an exporter, say) can be granted EXECUTE and read per-queue COUNTS with no grant
    on the pgmq schema, and a queue created later needs no new grant; EXECUTE is then revoked from
    PUBLIC (a definer function is callable by every role otherwise). Grants to named roles are the
    caller's.

    A queue whose archive table is missing counts 0, as one the function does not list does in
    `queue_metrics`: on pgmq releases that create the archive table lazily that is "never archived".
    On releases that create both tables together a missing one was dropped, which this cannot tell
    apart; a consumer who needs that distinction counts the queues itself."""
    fn = qualified(name, "dead-letter function")
    secs = int(default_window.total_seconds())
    definer = "SECURITY DEFINER\nSET search_path = pg_catalog, pg_temp\n" if security_definer else ""
    create = f"""
CREATE OR REPLACE FUNCTION {fn}(p_window interval DEFAULT interval '{secs} seconds')
RETURNS TABLE(queue_name text, recent_dead bigint)
LANGUAGE plpgsql
STABLE
{definer}AS $$
DECLARE q text; n bigint;
BEGIN
  FOR q IN SELECT ql.queue_name FROM pgmq.list_queues() ql LOOP
    BEGIN
      EXECUTE format('SELECT count(*) FROM pgmq.%I WHERE archived_at > now() - $1', 'a_' || q)
        INTO n USING p_window;
    EXCEPTION WHEN undefined_table THEN
      n := 0;
    END;
    queue_name := q;
    recent_dead := COALESCE(n, 0);
    RETURN NEXT;
  END LOOP;
END $$
"""
    if not security_definer:
        return [create]
    return [create, f"REVOKE EXECUTE ON FUNCTION {fn}(interval) FROM PUBLIC"]
