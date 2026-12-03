"""JobStore and GateStore: the only SQL that touches the job table and the claim gate (extra `[sql]`).

THE TABLES ARE THE CONSUMER'S. Their schema-qualified names are arguments (validated: they are
interpolated), and `ddl()` returns the shapes these statements expect, for a consumer's migration
or a test. Postgres only (`FOR UPDATE SKIP LOCKED`, `jsonb`, partial unique indexes).

    queued -> running -> succeeded | failed | canceled      (and running -> canceling -> canceled)

THREE DOORS INTO `running`, and every one honours the claim gate inside its own statement, so no
caller can claim past it and there is no window between checking and claiming: `claim_next` (a
worker takes the oldest due row), `start` (a caller starts a row it created), and `open_running`
(a row inserted straight as running, for work the calling process runs itself).

THE CLAIM GATE is a singleton row (`id = 1`) a deploy holds so the queue accumulates instead of
refilling a worker the instant a job ends. Its `until` is the deadman: a gate whose owner died stops
holding at `until` by itself (`gate.summarize` names the lapse, which is the failure worth seeing).

`report` folds the heartbeat in AND returns `cancel_requested` in the same round trip, so a
handler's progress call is also its cooperative-cancel check: one cheap UPDATE per step.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified

from .gate import GateState

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["COLUMNS", "GateStore", "JobStore", "ddl"]

#: The projection every read returns, so a list, a detail and a stream agree on the shape. Every
#: timestamp is cast to text: uncast, the wire format depends on whichever serialiser a caller uses.
COLUMNS = (
    "id, kind, status, step, total, progress, phase, eta_seconds, worker_id, started_at::text, "
    "heartbeat_at::text, updated_at::text, cancel_requested, attempts, max_attempts, "
    "args, result, error, created_at::text, finalized_at::text, trace_id, exec_trace_id"
)

#: The statuses the open-run unique index covers: a key is single-flight only while its job is open.
_OPEN = "('queued', 'running', 'canceling')"


def ddl(table: str, *, gate_table: str | None = None, steps_table: str | None = None) -> list[str]:
    """CREATE statements for the job table (and the gate and the step journal when named)."""
    t = qualified(table, "job table")
    idx = t.replace(".", "_")
    out = [
        f"""
CREATE TABLE IF NOT EXISTS {t} (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind             text NOT NULL,
    status           text NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued','running','succeeded','failed','canceling','canceled')),
    step             integer NOT NULL DEFAULT 0,
    total            integer,
    progress         real NOT NULL DEFAULT 0,
    phase            text,
    eta_seconds      integer,
    worker_id        text,
    started_at       timestamptz,
    heartbeat_at     timestamptz,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    cancel_requested boolean NOT NULL DEFAULT false,
    attempts         integer NOT NULL DEFAULT 0,
    max_attempts     integer NOT NULL DEFAULT 1,
    args             jsonb NOT NULL DEFAULT '{{}}',
    result           jsonb,
    error            text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    finalized_at     timestamptz,
    trace_id         text,
    exec_trace_id    text,
    peak_rss_bytes   bigint,
    idem_key         text,
    CHECK ((status IN ('succeeded','failed','canceled')) = (finalized_at IS NOT NULL))
)""",
        f"CREATE UNIQUE INDEX IF NOT EXISTS {idx}_idem_open_uq ON {t} (idem_key) "
        f"WHERE idem_key IS NOT NULL AND status IN {_OPEN}",
    ]
    if gate_table is not None:
        g = qualified(gate_table, "gate table")
        out.append(f"""
CREATE TABLE IF NOT EXISTS {g} (
    id      smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    active  boolean NOT NULL DEFAULT false,
    reason  text NOT NULL DEFAULT '',
    until   timestamptz,
    set_by  text NOT NULL DEFAULT '',
    set_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (NOT active OR until IS NOT NULL)
)""")
    if steps_table is not None:
        s = qualified(steps_table, "step journal table")
        out.append(f"""
CREATE TABLE IF NOT EXISTS {s} (
    job_id      bigint NOT NULL REFERENCES {t}(id) ON DELETE CASCADE,
    step_key    text NOT NULL,
    status      text NOT NULL DEFAULT 'done',
    attempt     int NOT NULL DEFAULT 1,
    result      jsonb,
    finished_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, step_key)
)""")
    return out


def _no_trace() -> str | None:
    return None


class _Sql:
    def __init__(self, session: Any) -> None:
        self.session = session

    async def _rows(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        res = await self.session.execute(text(sql), params)
        return [dict(r) for r in res.mappings()]

    async def _scalar(self, sql: str, **params: Any) -> Any:
        res = await self.session.execute(text(sql), params)
        return res.scalar()


class JobStore(_Sql):
    """Every statement on the job table. The session is the caller's; nothing here commits."""

    def __init__(
        self,
        session: Any,
        table: str,
        *,
        gate_table: str | None = None,
        trace_id: Callable[[], str | None] = _no_trace,
    ) -> None:
        super().__init__(session)
        self.table: str = qualified(table, "job table")
        self.gate_table: str | None = qualified(gate_table, "gate table") if gate_table is not None else None
        self._trace_id = trace_id

    def _gate_closed(self) -> str:
        """The predicate that is TRUE while the gate does not hold (always true with no gate)."""
        if self.gate_table is None:
            return "TRUE"
        return f"NOT EXISTS (SELECT 1 FROM {self.gate_table} g WHERE g.id = 1 AND g.active AND now() < g.until)"

    async def create(
        self, kind: str, *, args: dict[str, Any] | None = None, total: int | None = None, max_attempts: int = 1
    ) -> int:
        """Insert a queued job; returns its id. Stamps the ENQUEUEING trace (a join key: which
        request asked for this work), NULL when nothing is traced."""
        return int(
            await self._scalar(
                f"""
            INSERT INTO {self.table} (kind, args, total, max_attempts, trace_id)
            VALUES (:k, CAST(:a AS jsonb), :t, :m, :tid) RETURNING id
        """,
                k=kind,
                a=json.dumps(args or {}),
                t=total,
                m=max_attempts,
                tid=self._trace_id(),
            )
        )

    async def claim_next(self, *, worker_id: str, kinds: list[str] | None = None) -> dict[str, Any] | None:
        """Atomically claim the oldest queued job (SKIP LOCKED: concurrent workers never take the
        same row); queued -> running, stamping the worker, the heartbeat, THIS attempt's start and
        the attempt count. `kinds` restricts the claim to a lane; None claims any kind. None when
        nothing is due, or the gate holds."""
        lane = " AND kind = ANY(:kinds)" if kinds else ""
        params: dict[str, Any] = {"w": worker_id}
        if kinds:
            params["kinds"] = list(kinds)
        rows = await self._rows(
            f"""
            UPDATE {self.table}
               SET status='running', worker_id=:w, heartbeat_at=now(), updated_at=now(),
                   started_at=now(), attempts=attempts+1
             WHERE id = (SELECT id FROM {self.table}
                          WHERE status='queued'{lane}
                            AND {self._gate_closed()}
                          ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
            RETURNING {COLUMNS}
        """,
            **params,
        )
        return rows[0] if rows else None

    async def start(self, job_id: int, *, worker_id: str, total: int | None = None) -> bool:
        """queued -> running for a row the caller created. Returns whether it STARTED: a held gate is
        a no-op, and a no-op that read like success would let a caller run work whose row stays
        queued, which a worker then runs again on release."""
        rows = await self._rows(
            f"""
            UPDATE {self.table} SET status='running', worker_id=:w, heartbeat_at=now(), updated_at=now(),
                started_at=now(), total=COALESCE(:t, total), attempts=attempts+1
            WHERE id=:id AND {self._gate_closed()}
            RETURNING id
        """,
            id=job_id,
            w=worker_id,
            t=total,
        )
        return bool(rows)

    async def open_running(
        self, kind: str, *, args: dict[str, Any], idem_key: str, worker_id: str
    ) -> tuple[int | None, bool, dict[str, Any] | None]:
        """Insert a job straight as `running` for work this process runs itself: no worker ever sees
        it queued, and max_attempts=1, so a stall is reaped `failed`, never requeued onto a worker
        with no handler for it. SINGLE-FLIGHT on `idem_key` (the open-run unique index).

        Returns (id, created, that row's args): created=False with an id = an open run of this key
        already exists; (None, False, None) = the gate holds."""
        rows = await self._rows(
            f"""
            INSERT INTO {self.table} (kind, args, max_attempts, trace_id, idem_key, status, worker_id,
                                      heartbeat_at, started_at, attempts)
            SELECT :k, CAST(:a AS jsonb), 1, :tid, :ik, 'running', :w, now(), now(), 1
             WHERE {self._gate_closed()}
            ON CONFLICT (idem_key) WHERE idem_key IS NOT NULL AND status IN {_OPEN}
               DO NOTHING
            RETURNING id
        """,
            k=kind,
            a=json.dumps(args),
            tid=self._trace_id(),
            ik=idem_key,
            w=worker_id,
        )
        if rows:
            return int(rows[0]["id"]), True, args
        held = await self._rows(
            f"SELECT id, args FROM {self.table} WHERE idem_key = :ik AND status IN {_OPEN}", ik=idem_key
        )
        return (int(held[0]["id"]), False, held[0]["args"]) if held else (None, False, None)

    async def stamp_exec_trace(self, job_id: int) -> None:
        """Record the CURRENT trace as this job's execution trace (distinct from the enqueueing one).
        A non-positive id or no trace writes nothing; COALESCE keeps an untraced retry from blanking
        the first attempt's trace."""
        if job_id <= 0:
            return
        tid = self._trace_id()
        if tid is None:
            return
        await self.session.execute(
            text(f"UPDATE {self.table} SET exec_trace_id=COALESCE(:tid, exec_trace_id) WHERE id=:id"),
            {"id": job_id, "tid": tid},
        )

    async def report(
        self,
        job_id: int,
        *,
        step: int,
        total: int | None = None,
        phase: str | None = None,
        eta_seconds: int | None = None,
    ) -> bool:
        """Progress + heartbeat in place; returns `cancel_requested`. `total` may refine mid-run (None
        keeps the prior). The ratio is computed here: dividing in SQL would bind one parameter as
        both an integer and a real, which asyncpg refuses as ambiguous."""
        prog = min(1.0, step / total) if (total and total > 0) else None
        cancel = await self._scalar(
            f"""
            UPDATE {self.table}
               SET step=:s, total=COALESCE(:t, total), progress=COALESCE(:prog, progress),
                   phase=COALESCE(:p, phase), eta_seconds=:e, heartbeat_at=now(), updated_at=now()
             WHERE id=:id
            RETURNING cancel_requested
        """,
            id=job_id,
            s=step,
            t=total,
            prog=prog,
            p=phase,
            e=eta_seconds,
        )
        return bool(cancel)

    async def heartbeat(self, job_id: int, *, peak_rss_bytes: int = 0) -> None:
        """Liveness only, for a handler that never reports. Same effect as `heartbeat.beat_statement`."""
        await self.session.execute(
            text(
                f"UPDATE {self.table} SET heartbeat_at=now(), updated_at=now(), "
                "    peak_rss_bytes = CASE WHEN :rss > 0 "
                "        THEN GREATEST(COALESCE(peak_rss_bytes, 0), :rss) ELSE peak_rss_bytes END "
                "WHERE id=:id AND status='running'"
            ),
            {"id": job_id, "rss": int(peak_rss_bytes)},
        )

    async def finish(self, job_id: int, *, result: dict[str, Any] | None = None) -> None:
        """-> succeeded, storing `result`."""
        await self.session.execute(
            text(f"""
            UPDATE {self.table} SET status='succeeded', result=CAST(:r AS jsonb), progress=1.0,
                finalized_at=now(), updated_at=now()
            WHERE id=:id
        """),
            {"id": job_id, "r": json.dumps(result) if result is not None else None},
        )

    async def fail(self, job_id: int, *, error: str) -> None:
        """-> failed, storing `error` (capped at 4000 characters)."""
        await self.session.execute(
            text(
                f"UPDATE {self.table} SET status='failed', error=:e, finalized_at=now(), updated_at=now() WHERE id=:id"
            ),
            {"id": job_id, "e": error[:4000]},
        )

    async def request_cancel(self, job_id: int) -> bool:
        """Flag a live job to cancel (the handler finalizes on its next report). False when terminal."""
        v = await self._scalar(
            f"""
            UPDATE {self.table} SET status='canceling', cancel_requested=true, updated_at=now()
            WHERE id=:id AND status IN ('queued','running') RETURNING id
        """,
            id=job_id,
        )
        return v is not None

    async def mark_canceled(self, job_id: int) -> None:
        """-> canceled."""
        await self.session.execute(
            text(f"UPDATE {self.table} SET status='canceled', finalized_at=now(), updated_at=now() WHERE id=:id"),
            {"id": job_id},
        )

    async def get(self, job_id: int) -> dict[str, Any] | None:
        """One job, or None."""
        rows = await self._rows(f"SELECT {COLUMNS} FROM {self.table} WHERE id=:id", id=job_id)
        return rows[0] if rows else None

    async def recent(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Open jobs (running, queued, canceling) first, then the most recent finalized."""
        return await self._rows(
            f"""
            SELECT {COLUMNS} FROM {self.table}
            ORDER BY (status IN ('running','queued','canceling')) DESC, created_at DESC
            LIMIT :n
        """,
            n=limit,
        )

    async def reap_stalled(self, *, max_age_s: int) -> dict[str, int]:
        """Rescue running jobs whose heartbeat went stale (the worker died mid-job): one with attempts
        left goes back to QUEUED (its start cleared, so the next attempt's elapsed time is its own);
        an exhausted one fails. Returns {"requeued": n, "failed": n}.

        The error it stamps names the SYMPTOM ("stalled: no heartbeat"), never the cause: pair it
        with the run's own `job_memory_pressure` lines before concluding anything."""
        rows = await self._rows(
            f"""
            WITH stalled AS (
                SELECT id, attempts < max_attempts AS retryable
                FROM {self.table}
                WHERE status = 'running'
                  AND heartbeat_at < now() - make_interval(secs => :s)
                FOR UPDATE SKIP LOCKED
            ), requeued AS (
                UPDATE {self.table} j SET status='queued', worker_id=NULL, phase=NULL, started_at=NULL,
                       error='stalled: no heartbeat — requeued', updated_at=now()
                FROM stalled WHERE j.id = stalled.id AND stalled.retryable
                RETURNING j.id
            ), failed AS (
                UPDATE {self.table} j SET status='failed', error='stalled: no heartbeat',
                       finalized_at=now(), updated_at=now()
                FROM stalled WHERE j.id = stalled.id AND NOT stalled.retryable
                RETURNING j.id
            )
            SELECT (SELECT count(*) FROM requeued)::int AS requeued,
                   (SELECT count(*) FROM failed)::int   AS failed
        """,
            s=max_age_s,
        )
        r = rows[0]
        return {"requeued": int(r["requeued"]), "failed": int(r["failed"])}


class GateStore(_Sql):
    """The claim gate's read, with the backlog behind it. Written by whatever holds the gate (a
    deploy script, renewing a short lease); this store never writes it."""

    def __init__(self, session: Any, gate_table: str, *, table: str) -> None:
        super().__init__(session)
        self.gate_table: str = qualified(gate_table, "gate table")
        self.table: str = qualified(table, "job table")

    async def state(self) -> GateState | None:
        """None when the singleton row is absent (no gate). Raises when the table is missing: the
        caller owns that (`gate.plane` reports `unknown`)."""
        rows = await self._rows(f"""
            SELECT g.active, (g.active AND now() < g.until) AS effective,
                   g.reason, g.until, g.set_by, g.set_at,
                   (SELECT count(*) FROM {self.table} WHERE status = 'queued')  AS queued,
                   (SELECT count(*) FROM {self.table} WHERE status = 'running') AS running
              FROM {self.gate_table} g WHERE g.id = 1
        """)
        if not rows:
            return None
        r = rows[0]
        return GateState(
            active=bool(r["active"]),
            effective=bool(r["effective"]),
            reason=r["reason"] or "",
            until=r["until"],
            set_by=r["set_by"] or "",
            set_at=r["set_at"],
            queued=int(r["queued"]),
            running=int(r["running"]),
        )
