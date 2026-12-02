"""The reconnecting wake-up wires: hold one subscription for process life, whose only job is to WAKE
something (a `WakeFanout`, a revision bump). Extra `[daemon]`: tenacity is the reconnect policy.

    pg_listen_forever   one Postgres LISTEN, a `SELECT 1` keepalive (the driver does not surface a
                        silently dropped socket), reconnect `retry_s` after any error, the
                        connection closed on every exit including cancellation
    nats_wake_forever   one NATS subscription; the client owns its own reconnect, this loop survives
                        a dead server at connect and a `flush` keepalive detects a half-open link

The connection factory is the CALLER'S, already bound to its address and session settings
(`functools.partial(asyncpg.connect, dsn, server_settings=...)`, or `nats.connect` with its reconnect
options): this module imports neither driver. Connect DIRECT to Postgres: a transaction-pooling
proxy silently orphans a session LISTEN.

Checked first: `asyncpg-listen` (PyPI). Rejected: its `notification_timeout` treats a silent channel
as dead, and a wake channel can be silent for hours by design.

The log EVENT NAMES are an interface (log queries key on them): `<event_prefix>_connected` once per
connect, `<event_prefix>_reconnect` (with `err`) on every drop. What fails silently here: a wire
that never connects. It lands as that reconnect warning every `retry_s`, and `on_state(False)`, which
the caller wires to a gauge something outside the process reads.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Protocol

from tenacity import AsyncRetrying, retry_if_exception_type, stop_never, wait_fixed

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from platform_kit.daemon.cadence import EventLog

KEEPALIVE_S = 30.0
PG_RETRY_S = 2.0
NATS_RETRY_S = 3.0


class ListenConnection(Protocol):
    """The slice of an asyncpg connection a LISTEN holds."""

    async def add_listener(self, channel: str, callback: Callable[..., object]) -> object: ...

    async def execute(self, query: str, /) -> object: ...

    async def close(self) -> object: ...


class NatsMessage(Protocol):
    @property
    def subject(self) -> str: ...


class NatsConnection(Protocol):
    """The slice of a NATS client a wake subscription holds."""

    async def subscribe(self, subject: str, *, cb: Callable[[Any], Awaitable[None]]) -> object: ...

    async def flush(self, timeout: float = ...) -> object: ...


def _forever(wait_s: float) -> AsyncRetrying:
    """Retry ANY exception, forever, `wait_s` apart (cancellation is not an Exception)."""
    return AsyncRetrying(retry=retry_if_exception_type(Exception), stop=stop_never, wait=wait_fixed(wait_s))


async def pg_listen_forever(
    connect: Callable[[], Awaitable[ListenConnection]],
    channel: str,
    callback: Callable[[Any, int, str, str], object],
    *,
    event_prefix: str,
    log: EventLog,
    on_state: Callable[[bool], object] | None = None,
    keepalive_s: float = KEEPALIVE_S,
    retry_s: float = PG_RETRY_S,
    log_fields: Mapping[str, Any] | None = None,
) -> None:
    """Hold one LISTEN on `channel` for process life; reconnect on any error.

    `callback` has the driver's sync listener signature `(conn, pid, channel, payload)`.
    `on_state(True)` once listening, `on_state(False)` on every drop and on exit. `log_fields` join
    `channel` on the connected line.
    """
    extra = dict(log_fields or {})
    async for attempt in _forever(retry_s):
        with attempt:
            conn: ListenConnection | None = None
            try:
                conn = await connect()
                await conn.add_listener(channel, callback)
                if on_state is not None:
                    on_state(True)
                log.info(f"{event_prefix}_connected", channel=channel, **extra)
                while True:
                    await asyncio.sleep(keepalive_s)
                    await conn.execute("SELECT 1")  # keepalive: detect a half-open socket
            except Exception as exc:
                log.warning(f"{event_prefix}_reconnect", err=str(exc))
                raise
            finally:
                if on_state is not None:
                    on_state(False)
                if conn is not None:
                    with contextlib.suppress(Exception):
                        await conn.close()


async def nats_wake_forever(
    connect: Callable[[], Awaitable[NatsConnection]],
    subject: str,
    on_key: Callable[[str], object],
    *,
    event_prefix: str,
    log: EventLog,
    keepalive_s: float = KEEPALIVE_S,
    retry_s: float = NATS_RETRY_S,
    log_fields: Mapping[str, Any] | None = None,
) -> None:
    """Subscribe `subject` (a wildcard such as `events.>`) and call `on_key(last subject token)` per
    message, for process life. `log_fields` go on the connected line."""
    extra = dict(log_fields or {})

    async def _on_msg(msg: NatsMessage) -> None:
        on_key(msg.subject.rsplit(".", 1)[-1])

    async for attempt in _forever(retry_s):
        with attempt:
            try:
                nc = await connect()
                await nc.subscribe(subject, cb=_on_msg)
                log.info(f"{event_prefix}_connected", **extra)
                while True:
                    await asyncio.sleep(keepalive_s)
                    await nc.flush(timeout=5)  # keepalive: detect a half-open link
            except Exception as exc:
                log.warning(f"{event_prefix}_reconnect", err=str(exc))
                raise
