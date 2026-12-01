"""platform_kit.daemon.lock: held, refused (naming the holder), and LOST on a connection that fails or goes silent.

The fake is the half-open socket: it answers nothing and raises TimeoutError only when the caller
passed a per-call `timeout`, so an unbounded ping hangs the test's own deadline instead of passing.
The real-Postgres half is `test_lock_pg.py`.
"""

from __future__ import annotations

import asyncio

import pytest

from platform_kit.daemon import lock

DEADLINE_S = 5.0


class _Conn:
    def __init__(
        self, *, silent: bool = False, held_by: list[dict[str, object]] | None = None, fail: bool = False
    ) -> None:
        self.silent, self.held_by, self.fail = silent, held_by, fail
        self.ping_timeouts: list[float | None] = []
        self.close_timeouts: list[float | None] = []

    async def fetchval(self, query: str, *args: object, timeout: float | None = None) -> object:
        if query == lock.TRY_LOCK_SQL:
            return self.held_by is None
        self.ping_timeouts.append(timeout)
        if self.fail:
            raise ConnectionResetError("gone")
        if not self.silent:
            return 1
        if timeout is None:
            await asyncio.Event().wait()  # no bound: wait on the dead socket forever
        await asyncio.sleep(timeout or 0)
        raise TimeoutError

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        assert query == lock.HOLDERS_SQL
        return list(self.held_by or [])

    async def close(self, *, timeout: float | None = None) -> None:
        self.close_timeouts.append(timeout)
        if self.silent and timeout is None:
            await asyncio.Event().wait()


async def _hold(conn: _Conn, *, body_s: float) -> None:
    async def connect() -> _Conn:
        return conn

    async with lock.single_daemon_lock(connect, "t-lock", keepalive_s=0.05, ping_timeout_s=0.1) as key:
        assert key == lock.lock_key("t-lock")
        await asyncio.sleep(body_s)


async def test_a_connection_that_goes_silent_ends_the_body_as_lock_lost() -> None:
    conn = _Conn(silent=True)
    with pytest.raises(lock.LockLost, match="t-lock"):
        await asyncio.wait_for(_hold(conn, body_s=60.0), DEADLINE_S)
    assert conn.ping_timeouts == [0.1], "one ping, bounded, and the keepalive stopped after it"
    assert conn.close_timeouts == [0.1], "the close on the dead connection is bounded too"


async def test_a_ping_that_fails_ends_the_body_as_lock_lost_chained_to_the_cause() -> None:
    with pytest.raises(lock.LockLost) as info:
        await asyncio.wait_for(_hold(_Conn(fail=True), body_s=60.0), DEADLINE_S)
    assert isinstance(info.value.__cause__, ConnectionResetError)


async def test_a_healthy_connection_is_pinged_and_the_body_finishes() -> None:
    conn = _Conn()
    await asyncio.wait_for(_hold(conn, body_s=0.3), DEADLINE_S)  # no LockLost: the guard did not misfire
    assert len(conn.ping_timeouts) >= 2
    assert set(conn.ping_timeouts) == {0.1}
    assert conn.close_timeouts == [0.1]


async def test_a_held_lock_refuses_the_second_process_naming_the_holder_and_runs_nothing() -> None:
    ran: list[bool] = []
    conn = _Conn(held_by=[{"pid": 42, "app": "worker-a"}])

    async def connect() -> _Conn:
        return conn

    with pytest.raises(lock.LockHeld, match=r"worker-a \(pid 42\)") as info:
        async with lock.single_daemon_lock(connect, "t-lock"):
            ran.append(True)
    assert not ran
    assert info.value.holders == [{"pid": 42, "app": "worker-a"}]
    assert conn.close_timeouts == [lock.PING_TIMEOUT_S]


def test_a_holder_that_exited_meanwhile_is_said_so() -> None:
    assert "a backend that exited meanwhile" in str(lock.LockHeld("x", []))


async def test_a_cancel_from_outside_is_not_dressed_up_as_lock_lost() -> None:
    task = asyncio.create_task(_hold(_Conn(), body_s=60.0))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_the_key_is_stable_non_negative_and_63_bit() -> None:
    assert lock.lock_key("dispatcher") == lock.lock_key("dispatcher")
    assert lock.lock_key("a") != lock.lock_key("b")
    assert all(0 <= lock.lock_key(n) < 2**63 for n in ("", "a", "dispatcher", "x" * 500))


def test_the_default_bound_is_shorter_than_the_keepalive_interval() -> None:
    assert 0 < lock.PING_TIMEOUT_S < lock.KEEPALIVE_S
