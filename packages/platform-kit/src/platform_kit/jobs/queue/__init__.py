"""A Postgres job queue on ONE table that is the queue, the progress store and the result store.

Stdlib only. The mechanism this package names lives beside it, one concern per module:

    heartbeat    the off-loop liveness beat (an OS thread a CPU-bound handler cannot starve), its
                 `Writer` Protocol and a DB-API writer, the container memory watch   (stdlib)
    store        `JobStore`, every statement on the job table; `GateStore`, the claim gate's read;
                 `ddl()`, the shapes both expect                                       (extra `[sql]`)
    journal      `StepJournal`, the completed-step record a retry skips over          (extra `[sql]`)
    client       `JobQueue`: enqueue, progress-as-cancel-check, finalize, the phase clock (`[sql]`)
    worker       `Worker`: the serial SKIP LOCKED poll loop, its lifecycle and the stall reaper (`[sql]`)
    background   `BackgroundRuns`: accept a run, answer with its job id, run it in this process (`[sql]`)
    eta          the per-step ETA model, its process-local tracker, and the verdict on it  (stdlib)
    gate         the claim gate's health verdict: ok, maintenance, or a lease that lapsed  (stdlib)
    hold         a budget-held consumer reads as maintenance, never as a stalled queue     (stdlib)

WHY A POLL AND NOT LISTEN/NOTIFY. A worker claims the oldest due row with `FOR UPDATE SKIP
LOCKED` and polls when the queue is empty. LISTEN holds a session-level subscription a
transaction-pooling proxy (pgbouncer in transaction mode) cannot keep, so the poll is what makes the
queue work behind one; SKIP LOCKED is what makes a second worker safe.

WHAT THE CALLER OWNS. The table names, the session factory, the trace-id read, the job kinds and
the lanes are arguments: the package names no table and holds no process state of its own beyond
what one instance carries. The DDL is the caller's migration (`store.ddl` documents the shape).

This module holds the types the rest share: the handler signature, the two exceptions, the
`KindRegistry`, the `Unit` a run reports onto and the `Hooks` that carry the caller's telemetry.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from operator import itemgetter
from typing import Any, Protocol

from platform_kit.registry import Registry

__all__ = [
    "Handler",
    "Hooks",
    "JobCanceled",
    "JobEnqueueFailed",
    "JobLog",
    "KindRegistry",
    "SessionFactory",
    "Unit",
    "UnitFactory",
    "null_unit",
    "parse_lane",
]

#: () -> an async session context manager (`async with sessions() as s:`), a SQLAlchemy
#: `AsyncSession` in practice. Called once per statement group: progress must be COMMITTED while
#: the work it describes is still running, so the queue never shares a caller's transaction.
SessionFactory = Callable[[], AbstractAsyncContextManager[Any]]

#: handler(session, args, job_id) -> a result dict (stored as the job's result) or None. A handler
#: does the work and reports progress; the WORKER owns the row's lifecycle, never the handler.
Handler = Callable[[Any, dict[str, Any], int], Awaitable[dict[str, Any] | None]]


class JobCanceled(Exception):
    """Raised by a handler that observed a cancel request: the job is finalized `canceled`, not
    `failed`. Cooperative: the handler unwinds where it was told to; nothing is killed."""


class JobEnqueueFailed(RuntimeError):
    """The job could not be recorded. Raised, never a sentinel id: a caller that answered "queued"
    with an id that can never resolve has told its user a job exists that does not."""


class JobLog(Protocol):
    """A structured logger: an event name and keyword fields. A structlog logger fits, which keeps
    a consumer's event names and fields byte-equal to what its log queries match."""

    def info(self, event: str, /, **kw: Any) -> Any: ...

    def warning(self, event: str, /, **kw: Any) -> Any: ...

    def exception(self, event: str, /, **kw: Any) -> Any: ...


class _StdlibLog:
    """`JobLog` over a stdlib logger: the event first, the fields after it, sorted."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    @staticmethod
    def _line(event: str, kw: dict[str, Any]) -> str:
        return " ".join([event, *(f"{k}={kw[k]!r}" for k in sorted(kw))])

    def info(self, event: str, /, **kw: Any) -> None:
        self._logger.info(self._line(event, kw))

    def warning(self, event: str, /, **kw: Any) -> None:
        self._logger.warning(self._line(event, kw))

    def exception(self, event: str, /, **kw: Any) -> None:
        self._logger.exception(self._line(event, kw))


class Unit(Protocol):
    """The timeline unit one run reports onto (a span plus a durable row, in practice). The queue
    states an outcome on it explicitly, because the worker CATCHES every handler exception in
    order to finalize the row, so nothing escapes for the unit to observe on its own."""

    def note(self, **attrs: Any) -> None: ...

    def fail(self, error: str) -> None: ...

    def cancelled(self) -> None: ...


#: (name, ref, attrs) -> an async context manager yielding the `Unit` for one run. `name` is the
#: job kind (a series name, so never the id), `ref` points back at the job row ("<table>:<id>").
UnitFactory = Callable[[str, str, Mapping[str, Any]], AbstractAsyncContextManager[Unit]]


class _NullUnit:
    def note(self, **attrs: Any) -> None:
        return None

    def fail(self, error: str) -> None:
        return None

    def cancelled(self) -> None:
        return None


_NULL_UNIT = _NullUnit()


@asynccontextmanager
async def null_unit(name: str, ref: str, attrs: Mapping[str, Any]) -> AsyncIterator[Unit]:
    """The default `UnitFactory`: a unit that records nothing."""
    yield _NULL_UNIT


def _no_unit() -> Unit | None:
    return None


def _no_trace() -> str | None:
    return None


def _ignore(*_: object) -> None:
    return None


@dataclass(frozen=True)
class Hooks:
    """The caller's telemetry, injected. Every default records nothing (logging excepted).

    unit           `UnitFactory` for one run (a worker job, a background run)
    current_unit   the unit the calling code is inside, or None (the ETA verdict is noted onto it)
    on_failure     (exception or message, error type or None): mark the current span failed
    degraded       (reason): mark the current unit degraded, not failed (a journal that could not be
                   read: the run completes, but must not read as clean)
    trace_id       the current trace id, or None (stamped on a row at enqueue and at execution)
    log            the structured logger every event goes to
    """

    unit: UnitFactory = null_unit
    current_unit: Callable[[], Unit | None] = _no_unit
    on_failure: Callable[[BaseException | str, str | None], object] = _ignore
    degraded: Callable[[str], object] = _ignore
    trace_id: Callable[[], str | None] = _no_trace
    log: JobLog = field(default_factory=lambda: _StdlibLog(logging.getLogger("platform_kit.jobs.queue")))


class KindRegistry:
    """kind -> handler. Strict: a second registration of a kind raises (`platform_kit.registry`).

    Add a kind by registering a handler; the worker never changes.

        jobs = KindRegistry()

        @jobs.register("rebuild_index")
        async def rebuild(session, args, job_id): ...
    """

    def __init__(self) -> None:
        self._reg: Registry[tuple[str, Handler]] = Registry("job kind", key=itemgetter(0))

    def register(self, kind: str) -> Callable[[Handler], Handler]:
        """Decorator: bind `kind` to the handler it decorates."""

        def deco(fn: Handler) -> Handler:
            self._reg.add((kind, fn))
            return fn

        return deco

    def handler_for(self, kind: str) -> Handler | None:
        """The handler bound to `kind`, or None."""
        got = self._reg.get(kind)
        return got[1] if got else None

    def kinds(self) -> list[str]:
        """Every registered kind, sorted."""
        return sorted(self._reg)


def parse_lane(raw: str | None) -> list[str] | None:
    """A worker's LANE from a comma-separated list: the kinds it may claim, or None for any kind.

    WHY A LANE. The queue is FIFO over a serial worker, so one long job holds every short one
    behind it (head-of-line blocking). A second worker restricted to the light kinds is what makes
    a second container safe: heavy work stays serial and the short jobs stop waiting behind it.
    Blank (or only commas) is None. An unknown kind is kept, not dropped: claiming it fails loudly
    on the job as "no handler", where dropping it would narrow the lane silently.
    """
    picked = [k.strip() for k in (raw or "").split(",") if k.strip()]
    return picked or None
