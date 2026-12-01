"""platform_kit.daemon.lock against a real Postgres: one holder, the second refused by name, and a killed
backend that frees the lock AND ends the holder's body as LockLost (never an unlocked second writer)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import asyncpg  # type: ignore[import-untyped]  # ships no stubs
import pytest

from platform_kit.daemon import lock

from ..pg import dsn


def _connect(url: str, app: str) -> Any:
    async def connect() -> Any:
        return await asyncpg.connect(url, server_settings={"application_name": app})

    return connect


async def _wait_for_holder(url: str, key: int) -> list[dict[str, Any]]:
    conn = await asyncpg.connect(url)
    try:
        for _ in range(50):
            if held := await lock.holders(conn, key):
                return held
            await asyncio.sleep(0.1)
        return []
    finally:
        await conn.close()


async def test_one_holder_and_the_second_is_refused_naming_it() -> None:
    url = dsn().replace("+asyncpg", "")
    name = f"t-{uuid.uuid4().hex[:8]}"
    async with lock.single_daemon_lock(_connect(url, "first-daemon"), name) as key:
        assert await _wait_for_holder(url, key)
        with pytest.raises(lock.LockHeld, match="first-daemon"):
            async with lock.single_daemon_lock(_connect(url, "probe"), name):
                pytest.fail("a second holder ran its body")
    async with lock.single_daemon_lock(_connect(url, "after"), name):  # released on exit
        pass


async def test_killing_the_holders_backend_frees_the_lock_and_ends_its_body() -> None:
    url = dsn().replace("+asyncpg", "")
    name = f"t-{uuid.uuid4().hex[:8]}"

    async def first() -> None:
        async with lock.single_daemon_lock(_connect(url, "doomed"), name, keepalive_s=0.2):
            await asyncio.sleep(60)

    task = asyncio.create_task(first())
    held = await _wait_for_holder(url, lock.lock_key(name))
    assert len(held) == 1
    assert held[0]["app"] == "doomed"
    killer = await asyncpg.connect(url)
    try:
        await killer.fetchval("SELECT pg_terminate_backend($1)", held[0]["pid"])
    finally:
        await killer.close()
    with pytest.raises(lock.LockLost):
        await asyncio.wait_for(task, 10)
    async with lock.single_daemon_lock(_connect(url, "next"), name):  # the lock went with the backend
        pass
