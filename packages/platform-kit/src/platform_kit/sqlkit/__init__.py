"""The SQL helpers every SQL-touching tenant shares. Stdlib only: importing this needs no extra.

    qualified(name, what)   a consumer-supplied `schema.table`, validated because it is INTERPOLATED
                            into SQL (a bind cannot name a table). The library names no
                            table; every tenant that writes one takes its name from the consumer.
    identifier(name, what)  a consumer-supplied bare column / trigger name, validated for the same reason.
    savepoint(session)      one SAVEPOINT per member of a fan-out over a SHARED session.
    json_text(value)        a python value as the text a `CAST(:x AS jsonb)` bind takes.
    json_value(value)       a jsonb value read back: text decoded, anything else as is.
    jsonable(value)         a python value as JSON-native python for a response body (ISO datetimes,
                            sorted sets, tuples as lists), everything else untouched.
    sqlstate(exc)           the SQLSTATE an error carries, directly or through a wrapper's driver error.
    is_contention(exc)      the lock / serialization / deadlock SQLSTATEs a new attempt can clear.
    is_wire_desync(exc)     libpq's protocol desync, which carries no SQLSTATE.
    worklist_check(...)     the verdict on one pass over a horizon work-list (JAMMED / FILLING / healthy).

The classifiers read the exception by duck typing (`.sqlstate` on it, its `.orig` or its
`__cause__`; the text), so they need no driver and a test drives them with a stub;
`platform_kit.daemon.contention.retry_contention` is the bounded retry built on them.

`savepoint` lives here, not in `platform_kit.service.db`, so the watchdog runner, which is
stdlib, can use the ONE copy; `platform_kit.service.db.savepoint` re-exports it unchanged.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import math
import re
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

_QUALIFIED = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def qualified(name: str, what: str = "table") -> str:
    """`name` when it is a lower-case `schema.table`, else ValueError naming `what`."""
    if not isinstance(name, str) or not _QUALIFIED.match(name):
        raise ValueError(f"{what} {name!r} must be a lower-case schema.table")
    return name


def identifier(name: str, what: str = "column") -> str:
    """`name` when it is a bare lower-case identifier (a column, a trigger), else ValueError naming `what`."""
    if not isinstance(name, str) or not _IDENTIFIER.match(name):
        raise ValueError(f"{what} {name!r} must be a lower-case identifier")
    return name


class _NoSavepoint:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        return False


def savepoint(session: Any) -> Any:
    """A SAVEPOINT on a SHARED session (SQLAlchemy `begin_nested`), so one caller's failed SQL rolls
    back to the mark and the callers after it keep a live transaction.

        for probe in probes:
            try:
                async with savepoint(session):
                    await probe(session)
            except Exception: ...

    THE RULE IT ENFORCES: catching a SQL error does NOT un-abort a Postgres transaction. Every later
    statement on that connection then fails with InFailedSQLTransactionError -- including
    SQLAlchemy's own `SAVEPOINT sa_savepoint_N`, which is why the recovery has to be opened BEFORE
    the failure, not after it. Any fan-out over one session needs this around each member.

    A session without `begin_nested` gets a no-op, for test sentinels that stand in for a session
    without being one. That fallback is deliberately more permissive than Postgres, so a containment
    test must hand in a fake that HAS `begin_nested` and refuses it on an aborted transaction, the
    way the database does."""
    nested = getattr(session, "begin_nested", None)
    return nested() if nested is not None else _NoSavepoint()


def _plain(value: Any) -> Any:  # noqa: PLR0911 -- one return per JSON type
    if isinstance(value, float):
        return value if math.isfinite(value) else None  # jsonb rejects NaN/inf
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, set | frozenset):
        return [_plain(v) for v in sorted(value, key=str)]
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value) if value.is_finite() else None
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def json_text(value: Any) -> str | None:
    """`value` as JSON text for a jsonb bind; None stays SQL NULL. Never raises on a type it does
    not know (`str` of it): an audit write must never be the thing that fails. NaN/inf -> null,
    because jsonb refuses them; datetimes ISO-8601; sets sorted lists."""
    if value is None:
        return None
    return json.dumps(_plain(value), default=str, allow_nan=False)


def json_value(value: Any) -> Any:
    """A jsonb column as python: `json.loads` when the driver handed back TEXT, else `value` as is.

    A driver decodes json/jsonb on a typed read, but a raw-text statement has no result type and a
    codec-less path hands the text back: a `'[]'` then reads as a truthy two-character "list". None
    stays None. A jsonb scalar string arrives already decoded with no quotes left to parse, so read
    only columns whose JSON is a container (object / array) through this."""
    return json.loads(value) if isinstance(value, str) else value


def jsonable(value: Any) -> Any:
    """`value` as JSON-native python for a response body or a dump line: anything with `isoformat`
    (datetime, date, time) as its ISO text, sets and frozensets as sorted lists, tuples as lists,
    walked through dicts and lists. Everything else is returned AS IS (Decimal, NaN, keys): the
    caller's encoder renders it. Unlike `json_text`, which must never fail an audit write, this
    changes nothing it was not asked to, so a serialized body stays byte-equal across a refactor."""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: jsonable(x) for k, x in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(x) for x in value]
    if isinstance(value, set | frozenset):
        return sorted(jsonable(x) for x in value)
    return value


#: SQLSTATEs meaning "another transaction held it; the same statement can succeed on a new attempt".
#: 55P03 lock_not_available (a `lock_timeout` fired), 40001 serialization_failure, 40P01
#: deadlock_detected (the server picked this transaction as the victim). NOTHING ELSE: a unique or
#: foreign-key violation, a data exception or an aborted transaction (25P02) fails the same way on
#: every attempt, and a set that creeps toward "errors we saw once" turns a data bug into a
#: repeated write.
CONTENTION_SQLSTATES: frozenset[str] = frozenset({"55P03", "40001", "40P01"})

#: libpq's two protocol-desync messages, matched as TEXT because the error has no SQLSTATE: the
#: connection lost its place in the stream before the server could say anything structured.
WIRE_DESYNC_MARKERS: tuple[str, ...] = (
    "lost synchronization with server",
    "message contents do not agree with length",
)


def sqlstate(exc: BaseException) -> str | None:
    """The SQLSTATE an error carries, or None: `exc.sqlstate` (psycopg's attribute), else the same on
    the driver error a wrapper holds (SQLAlchemy's `.orig`, else `__cause__`). A wrapper with no
    SQLSTATE of its own must not read as "no SQLSTATE": that would hide contention behind it and
    let a server error pass as a wire desync."""
    for candidate in (exc, getattr(exc, "orig", None), exc.__cause__):
        code = getattr(candidate, "sqlstate", None)
        if isinstance(code, str):
            return code
    return None


def is_contention(exc: BaseException) -> bool:
    """True only for `CONTENTION_SQLSTATES`, read by `sqlstate()` (direct or through a wrapper).

    An exception without a SQLSTATE did not come from the server and is never contention.
    """
    return sqlstate(exc) in CONTENTION_SQLSTATES


def is_wire_desync(exc: BaseException) -> bool:
    """True for libpq's protocol desync and nothing near it.

    Narrow by construction: NO SQLSTATE (a server-reported error always has one, so every data and
    constraint failure is excluded) AND one of `WIRE_DESYNC_MARKERS`. A dropped connection, a
    refused connect, an authentication failure and a timeout word themselves differently and stay
    outside it: they have their own causes.
    """
    if sqlstate(exc) is not None:
        return False
    text = str(exc)
    return any(m in text for m in WIRE_DESYNC_MARKERS)


# -- the horizon work-list -------------------------------------------------------------------------
#
# A grader that walks "rows with no watermark past their horizon, oldest first, LIMIT n" has one
# failure mode: if the oldest n rows can never be graded (a data gap, a bind bug), they sit at the
# head of that ORDER BY forever. Each run re-scans them, grades nothing behind them, and returns a
# plausible `graded: 0`. A blocked work-list and a quiet one produce IDENTICAL output, so the jam is
# what makes the bug invisible. `worklist_check` names it, in two tiers:
#
#   JAMMED   a FULL scan (`scanned >= limit`) that graded nothing: work is unreachable, not quiet.
#   FILLING  un-gradeable residue already occupies half the cap: the head is silting up.
#
# `blocked` is a STATE, not an absence: a pass that says `graded: 0` without saying whether it was
# quiet or blocked has not reported an outcome. The healthy verdict gets a WORD (`HEALTHY`) where it
# is written down, so an absent note keeps meaning "no pass ran".

WORKLIST_JAMMED = "jammed"
WORKLIST_FILLING = "filling"
WORKLIST_HEALTHY = "healthy"


@dataclass(frozen=True)
class WorklistHealth:
    """The verdict on one pass over a work-list; `status` is None when healthy."""

    status: str | None
    scanned: int
    graded: int
    blocked: int
    limit: int

    @property
    def ok(self) -> bool:
        return self.status is None

    @property
    def word(self) -> str:
        """The status as a durable word: `HEALTHY` instead of None."""
        return self.status or WORKLIST_HEALTHY

    def as_dict(self) -> dict[str, Any]:
        """The one shape a pass folds into its own return value: the state and the boolean readers branch on."""
        return {
            "worklist_status": self.status,
            "pending_scanned": self.scanned,
            "blocked": self.blocked,
            "worklist_jammed": self.status == WORKLIST_JAMMED,
        }


class EventLog(Protocol):
    """A structured logger: an event name and keyword fields (a structlog logger fits)."""

    def error(self, event: str, /, **kw: Any) -> Any: ...

    def warning(self, event: str, /, **kw: Any) -> Any: ...


class _StdlibEvents:
    """`EventLog` over a stdlib logger: the event first, the fields after it, sorted."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    @staticmethod
    def _line(event: str, kw: dict[str, Any]) -> str:
        return " ".join([event, *(f"{k}={kw[k]!r}" for k in sorted(kw))])

    def error(self, event: str, /, **kw: Any) -> None:
        self._logger.error(self._line(event, kw))

    def warning(self, event: str, /, **kw: Any) -> None:
        self._logger.warning(self._line(event, kw))


_EVENTS = _StdlibEvents(logging.getLogger(__name__))


def worklist_assess(*, scanned: int, graded: int, blocked: int, limit: int) -> WorklistHealth:
    """The pure verdict. `blocked` counts rows the pass looked at and could not grade for a reason
    expected to persist (no data, no plan), never transient errors. A full scan that graded nothing
    is jammed even when `blocked` is 0: whatever the reason, the head of the queue is not moving."""
    if graded == 0 and scanned >= limit > 0:
        return WorklistHealth(WORKLIST_JAMMED, scanned, graded, blocked, limit)
    if limit > 0 and blocked * 2 >= limit:
        return WorklistHealth(WORKLIST_FILLING, scanned, graded, blocked, limit)
    return WorklistHealth(None, scanned, graded, blocked, limit)


def worklist_report(
    name: str, health: WorklistHealth, *, log: EventLog | None = None, **context: Any
) -> WorklistHealth:
    """Log the verdict at its tier and hand it back: JAMMED is an error (`<name>_worklist_jammed`),
    FILLING a warning (`<name>_worklist_filling`), healthy logs nothing."""
    events = log or _EVENTS
    fields = {"scanned": health.scanned, "limit": health.limit, "blocked": health.blocked, **context}
    if health.status == WORKLIST_JAMMED:
        events.error(f"{name}_worklist_jammed", **fields)
    elif health.status == WORKLIST_FILLING:
        events.warning(f"{name}_worklist_filling", **fields)
    return health


def worklist_check(
    name: str,
    *,
    scanned: int,
    graded: int,
    blocked: int,
    limit: int,
    log: EventLog | None = None,
    note: Callable[[str, WorklistHealth], object] | None = None,
    **context: Any,
) -> WorklistHealth:
    """Assess, report, then hand the verdict to `note` (the caller's durable record of it: a row
    attribute a watchdog reads). `note` is called for EVERY verdict, healthy included, because a
    durable record that only notes trouble cannot tell a healthy plane from one that never ran."""
    health = worklist_report(
        name, worklist_assess(scanned=scanned, graded=graded, blocked=blocked, limit=limit), log=log, **context
    )
    if note is not None:
        note(name, health)
    return health
