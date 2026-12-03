"""The gauge store over an async SQLAlchemy session (extra `[sql]`).

    session_execute(session)        -> an `AsyncExecute` (`:named` binds through `text()`)
    SessionTxn(session)             -> an `AsyncTxn` for `GaugePublisher(unit=...)`: execute + commit
    session_store(session, table)   -> an `AsyncGaugeStore` on that session; the caller commits
    session_unit(maker)             -> a `GaugePublisher(unit=...)` factory: a session per write

The statements, the store and the publisher are standard library (`gauge_store`, `gauge_publish`);
this module is the one place they meet a driver.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.daemon.gauge_store import AsyncExecute, AsyncGaugeStore

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager

__all__ = ["SessionTxn", "session_execute", "session_store", "session_unit"]


def session_execute(session: Any) -> AsyncExecute:
    """`session.execute(text(sql), params)`; -> its rows as dicts ([] for a statement with none)."""

    async def run(sql: str, params: Mapping[str, Any], /) -> Sequence[Mapping[str, Any]]:
        res = await session.execute(text(sql), dict(params))
        return [dict(r) for r in res.mappings().all()] if res.returns_rows else []

    return run


class SessionTxn:
    """An `AsyncTxn` over one async session."""

    def __init__(self, session: Any) -> None:
        self._s = session
        self._run = session_execute(session)

    async def execute(self, sql: str, params: Mapping[str, Any], /) -> Sequence[Mapping[str, Any]]:
        return await self._run(sql, params)

    async def commit(self) -> None:
        await self._s.commit()


def session_store(session: Any, table: str) -> AsyncGaugeStore:
    """An `AsyncGaugeStore` for `table` on `session`. The caller commits."""
    return AsyncGaugeStore(session_execute(session), table)


def session_unit(maker: Callable[[], Any]) -> Callable[[], AbstractAsyncContextManager[SessionTxn]]:
    """`maker` (an async session factory, called per write) -> the `unit` a `GaugePublisher` takes.
    `maker` is called at each write, so a factory resolved late (a lazily built engine) is honoured."""

    @asynccontextmanager
    async def unit() -> AsyncIterator[SessionTxn]:
        async with maker() as session:
            yield SessionTxn(session)

    return unit
