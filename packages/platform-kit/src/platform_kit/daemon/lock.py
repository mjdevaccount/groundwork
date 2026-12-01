"""One process per role: a session-level Postgres advisory lock held for the process's whole life.

    async with single_daemon_lock(connect, "dispatcher") as key:
        await run_forever(...)          # cancelled, as LockLost, if the holding connection dies

`connect` is the caller's zero-argument factory for a DIRECT connection (asyncpg-shaped: `fetchval`,
`fetch`, `close`; see `LockConnection`), with its DSN and `application_name` already bound. Direct,
never through a transaction pooler: transaction pooling hands the server session to another client
between statements, and a session lock with it. The library imports no driver.

  * `pg_try_advisory_lock(key)`, no waiting. Refused -> `LockHeld`, carrying each holder's
    application_name and pid, and the body never runs (the caller exits, one log line);
  * held -> the body runs, and a keepalive pings the holding connection every `keepalive_s`. A ping
    that fails OR does not answer within `ping_timeout_s` CANCELS the body and re-raises as
    `LockLost`: the lock went with the connection, so the loop must end and the supervisor restart
    it, never run on as a second, unlocked writer. The timeout is the half-open case: a silent
    partition fails no read, so an unbounded ping would wait while the body ran unlocked;
  * leaving the block closes the connection, which releases the lock; the close is bounded by the
    same timeout, so a dead connection cannot hold `LockLost` back.

`lock_key(name)` is a stable non-negative bigint (63 bits of blake2b, not `hash()`, which is salted
per process), so every process and any observer agree on it without a shared table. `HOLDERS_SQL`
is the observer's read too: who holds a key, by application_name.

Stdlib only: importing this needs no extra.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

#: Seconds between pings of the holding connection.
KEEPALIVE_S = 30.0
#: How long the holding connection may take to answer a ping (or a close) before it counts as gone.
#: Worst case the body runs unlocked for KEEPALIVE_S + PING_TIMEOUT_S after the connection dies.
PING_TIMEOUT_S = 10.0

TRY_LOCK_SQL = "SELECT pg_try_advisory_lock($1::bigint)"
PING_SQL = "SELECT 1"
#: Who holds `$1` (pid, application_name). A bigint key sits in pg_locks as classid = high 32 bits,
#: objid = low 32 bits, objsubid = 1; `lock_key` keys are non-negative, so the reassembly is exact.
HOLDERS_SQL = """
    SELECT a.pid, coalesce(nullif(a.application_name, ''), '?') AS app
    FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
    WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
      AND ((l.classid::bigint << 32) | l.objid::bigint) = $1::bigint
    ORDER BY a.pid
"""


class LockConnection(Protocol):
    """The holder's connection: the three calls the lock makes (asyncpg's `Connection` fits)."""

    async def fetchval(self, query: str, *args: Any, timeout: float | None = None) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> Any: ...

    async def close(self, *, timeout: float | None = None) -> None: ...


class LockHeld(RuntimeError):
    """Another backend holds the lock: this process is the second one. Nothing ran."""

    def __init__(self, name: str, holders: list[dict[str, Any]]) -> None:
        self.name: str = name
        self.holders: list[dict[str, Any]] = holders
        who = ", ".join(f"{h['app']} (pid {h['pid']})" for h in holders) or "a backend that exited meanwhile"
        super().__init__(f"single-daemon lock {name!r} is held by {who}")


class LockLost(RuntimeError):
    """The holding connection died or stopped answering: the lock is gone, so the body was cancelled."""


def lock_key(name: str) -> int:
    """The advisory-lock key for `name`: 63 bits of blake2b, so it is non-negative and stable."""
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big") >> 1


async def try_lock(conn: LockConnection, key: int) -> bool:
    """Take the session lock `key` on `conn` without waiting; True when this session now holds it."""
    return bool(await conn.fetchval(TRY_LOCK_SQL, key))


async def holders(conn: LockConnection, key: int) -> list[dict[str, Any]]:
    """The backends holding `key`: [{pid, app}], empty when nobody does."""
    return [dict(r) for r in await conn.fetch(HOLDERS_SQL, key)]


async def ping(conn: LockConnection, timeout_s: float) -> None:
    """Raise when the holding connection is gone, or does not answer within `timeout_s`."""
    await conn.fetchval(PING_SQL, timeout=timeout_s)


@contextlib.asynccontextmanager
async def single_daemon_lock(
    connect: Callable[[], Awaitable[LockConnection]],
    name: str,
    *,
    keepalive_s: float = KEEPALIVE_S,
    ping_timeout_s: float = PING_TIMEOUT_S,
) -> AsyncIterator[int]:
    """Hold lock `name` on a connection from `connect` for the life of the block; yields the key.

    Raises `LockHeld` (nothing ran) when another backend holds it, and `LockLost` when the holding
    connection fails, or stops answering for `ping_timeout_s`, while the body runs."""
    key = lock_key(name)
    conn = await connect()
    try:
        if not await try_lock(conn, key):
            raise LockHeld(name, await holders(conn, key))
        # always a task: an `async with` runs inside one
        body = cast("asyncio.Task[Any]", asyncio.current_task())
        lost: list[BaseException] = []

        async def _keepalive() -> None:
            while True:
                await asyncio.sleep(keepalive_s)
                try:
                    await ping(conn, ping_timeout_s)
                except Exception as exc:
                    lost.append(exc)
                    body.cancel()
                    return

        watch = asyncio.create_task(_keepalive(), name=f"daemon-lock-keepalive:{name}")
        try:
            yield key
        except asyncio.CancelledError:
            if not lost:
                raise
            body.uncancel()
            raise LockLost(f"single-daemon lock {name!r} lost: {lost[0]!r}") from lost[0]
        finally:
            watch.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watch
    finally:
        with contextlib.suppress(Exception):
            await conn.close(timeout=ping_timeout_s)
