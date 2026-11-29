"""SqlRepository -- the one session-bound repository base: bind the session once, four execute shapes.

Repositories own ALL SQL. Every repository binds a session and runs the same execute helpers;
that boilerplate lives here once, for a domain's repositories to extend (`platform_kit.sqlkit` is
stdlib-only: `qualified`, `savepoint`, `json_text`). The `db` extra.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class SqlRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _rows(self, sql: str, **p: Any) -> list[dict[str, Any]]:
        """Run SQL, return every row as a dict."""
        res = await self._session.execute(text(sql), p)
        return [dict(r._mapping) for r in res]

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


__all__ = ["SqlRepository"]
