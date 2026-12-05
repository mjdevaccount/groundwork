"""SqlRepository -- the one session-bound repository base: bind the session once, four execute shapes.

Repositories own ALL SQL. Every repository binds a session and runs the same execute helpers;
that boilerplate lives here once, for a domain's repositories to extend (`platform_kit.sqlkit` is
stdlib-only: `qualified`, `savepoint`, `json_text`). The `db` extra.

`_rows` holds the event loop for at most `INLINE_ROWS` rows. An async session's result is already
fetched by the time `execute` returns (the asyncpg, psycopg and aiosqlite adapters buffer every
non-streamed result), so turning it into dicts is pure CPU, and a wide read held the loop for its
whole length: 5.3M daily bars took 19.5s, every other request on the process waiting behind it.
Past `INLINE_ROWS` the rest is converted in a worker thread (`asyncio.to_thread`), which lets the
interpreter hand the loop back every switch interval; a small result never pays the thread hop.
"""

from __future__ import annotations

import asyncio
from itertools import islice
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.engine import Row

#: Rows `_rows` converts on the event loop before handing the rest to a worker thread (~7ms of
#: dict-building at ~3.6us a row): the bound on how long one read holds the loop.
INLINE_ROWS = 2_000


def _dicts(rows: Iterable[Row[Any]]) -> list[dict[str, Any]]:
    """Every row as a dict (the worker thread's half of `_rows`)."""
    return [dict(r._mapping) for r in rows]


async def rows_as_dicts(res: Iterable[Row[Any]]) -> list[dict[str, Any]]:
    """Every row of a buffered result as a dict, holding the event loop for at most `INLINE_ROWS`.

    Args:
        res: A result an async session's `execute` returned (fully buffered, so reading it does no
            I/O and is safe on another thread), or any iterable of rows. Not a `stream()` result.

    Returns:
        The rows in order. The first `INLINE_ROWS` are converted on the loop; the remainder, when
        there is one, in a worker thread.
    """
    rows = iter(res)  # iteration is the whole contract (1.1.1 called `fetchmany`, which a plain iterable lacks)
    head = _dicts(islice(rows, INLINE_ROWS))
    if len(head) < INLINE_ROWS:
        return head
    return head + await asyncio.to_thread(_dicts, rows)


class SqlRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _rows(self, sql: str, **p: Any) -> list[dict[str, Any]]:
        """Run SQL, return every row as a dict (a long result is converted off the loop: `rows_as_dicts`)."""
        res = await self._session.execute(text(sql), p)
        return await rows_as_dicts(res)

    async def _first(self, sql: str, **p: Any) -> dict[str, Any] | None:
        """Run SQL, return the first row as a dict (None when there is none)."""
        res = await self._session.execute(text(sql), p)
        row = res.mappings().first()
        return dict(row) if row else None

    async def _scalar(self, sql: str, **p: Any) -> Any:
        """Run SQL, return the first column of the first row (or None)."""
        res = await self._session.execute(text(sql), p)
        return res.scalar()

    async def _exec(self, sql: str, **p: Any) -> None:
        """Run SQL for side effects (INSERT/UPDATE/DDL); no return value."""
        await self._session.execute(text(sql), p)


__all__ = ["INLINE_ROWS", "SqlRepository", "rows_as_dicts"]
