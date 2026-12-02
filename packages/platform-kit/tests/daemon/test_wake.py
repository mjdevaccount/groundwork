"""wake: the reconnecting LISTEN and NATS wires.

The event names are an interface (log queries key on them), so they are asserted byte for byte,
with the parts that are behaviour rather than style: the connection closed on a drop AND on task
cancellation (the shutdown path), `on_state` following the connection, and the last subject token
reaching `on_key`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from platform_kit.daemon import wake
from platform_kit.daemon.cadence import WakeFanout


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, /, **kw: Any) -> None:
        self.events.append((event, kw))

    warning = info
    error = info


class _Conn:
    def __init__(self, *, fail_keepalive: bool, fail_close: bool = False) -> None:
        self.fail_keepalive = fail_keepalive
        self.fail_close = fail_close
        self.listeners: list[tuple[str, Any]] = []
        self.closed = False
        self.blocked = asyncio.Event()

    async def add_listener(self, channel: str, callback: Any) -> None:
        self.listeners.append((channel, callback))

    async def execute(self, query: str, /) -> None:
        if self.fail_keepalive:
            raise ConnectionError("socket dropped")
        self.blocked.set()
        await asyncio.Event().wait()

    async def close(self) -> None:
        self.closed = True
        if self.fail_close:
            raise ConnectionError("already gone")


def _connects(*outcomes: Any) -> Any:
    """A connect factory replaying outcomes; running out raises CancelledError to end the loop."""
    script = list(outcomes)

    async def connect() -> Any:
        if not script:
            raise asyncio.CancelledError
        nxt = script.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    return connect


async def test_a_drop_reconnects_closes_and_reports_state() -> None:
    first = _Conn(fail_keepalive=True, fail_close=True)  # a failing close is swallowed
    log, states = _Log(), list[bool]()
    with pytest.raises(asyncio.CancelledError):
        await wake.pg_listen_forever(
            _connects(ConnectionRefusedError("down"), first), "chan", lambda *a: None,
            event_prefix="x", log=log, on_state=states.append, keepalive_s=0.0, retry_s=0.0,
            log_fields={"app": "a1"},
        )  # fmt: skip
    assert log.events == [
        ("x_reconnect", {"err": "down"}),
        ("x_connected", {"channel": "chan", "app": "a1"}),
        ("x_reconnect", {"err": "socket dropped"}),
    ]
    assert first.closed and first.listeners[0][0] == "chan"
    assert states == [False, True, False, False]


async def test_cancellation_closes_the_connection_and_no_state_hook_is_fine() -> None:
    conn = _Conn(fail_keepalive=False)
    task = asyncio.create_task(
        wake.pg_listen_forever(_connects(conn), "chan", lambda *a: None, event_prefix="x",
                               log=_Log(), keepalive_s=0.0)
    )  # fmt: skip
    await asyncio.wait_for(conn.blocked.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert conn.closed


async def test_the_listen_callback_wakes_a_fanout() -> None:
    conn = _Conn(fail_keepalive=False)
    fan = WakeFanout()
    ev = fan.register("k1")
    task = asyncio.create_task(
        wake.pg_listen_forever(_connects(conn), "chan", fan.on_notify, event_prefix="x",
                               log=_Log(), keepalive_s=0.0)
    )  # fmt: skip
    await asyncio.wait_for(conn.blocked.wait(), 1)
    conn.listeners[0][1](conn, 1, "chan", "k1")
    assert ev.is_set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


class _Msg:
    def __init__(self, subject: str) -> None:
        self.subject = subject


class _NC:
    def __init__(self) -> None:
        self.subs: list[str] = []

    async def subscribe(self, subject: str, *, cb: Any) -> None:
        self.subs.append(subject)
        await cb(_Msg("events.k.k1"))

    async def flush(self, timeout: float = 0) -> None:
        raise TimeoutError("half-open")


async def test_nats_wakes_the_last_token_and_reconnects_on_a_half_open_link() -> None:
    nc = _NC()
    keys: list[str] = []
    log = _Log()
    with pytest.raises(asyncio.CancelledError):
        await wake.nats_wake_forever(
            _connects(OSError("no server"), nc), "events.k.>", keys.append, event_prefix="n",
            log=log, keepalive_s=0.0, retry_s=0.0, log_fields={"url": "nats://bus"},
        )  # fmt: skip
    assert keys == ["k1"] and nc.subs == ["events.k.>"]
    assert log.events == [
        ("n_reconnect", {"err": "no server"}),
        ("n_connected", {"url": "nats://bus"}),
        ("n_reconnect", {"err": "half-open"}),
    ]


def test_the_retry_policy_is_built_per_call_with_its_wait() -> None:
    policy = wake._forever(4.0)
    assert policy.wait.wait_fixed == 4.0  # type: ignore[attr-defined]
