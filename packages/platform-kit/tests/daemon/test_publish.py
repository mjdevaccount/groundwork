"""publish: the thread-backed side publisher.

The contract is that the CALLER never waits and never sees an error, and that every copy which
does not reach the wire is counted: a full queue, a publish before the loop is up, the message in
hand when the link fails, the messages still queued at stop, a publish after stop. The event names
are an interface and are asserted byte for byte. The loop thread is real; the client is a fake.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest

from platform_kit.daemon.publish import PublishStats, ThreadedPublisher

from ._log import RecordingLog as _Log


def _until(cond: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.005)


class _Conn:
    def __init__(self, *, fail_publish: bool = False, block: bool = False, fail_close: bool = False) -> None:
        self.fail_publish, self.block, self.fail_close = fail_publish, block, fail_close
        self.sent: list[tuple[str, bytes]] = []
        self.calls = 0
        self.closed = False

    async def publish(self, subject: str, payload: bytes) -> None:
        self.calls += 1
        if self.fail_publish:
            raise ConnectionError("link dropped")
        if self.block:
            await asyncio.Event().wait()
        self.sent.append((subject, payload))

    async def close(self) -> None:
        self.closed = True
        if self.fail_close:
            raise ConnectionError("already gone")


def _connects(*outcomes: Any) -> Any:
    script = list(outcomes)

    async def connect() -> Any:
        nxt = script.pop(0) if script else _Conn(block=True)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    return connect


def _started(p: ThreadedPublisher) -> ThreadedPublisher:
    p.start()
    _until(lambda: p._loop is not None)
    return p


def test_bad_bounds_are_refused() -> None:
    with pytest.raises(ValueError, match="queue_max"):
        ThreadedPublisher(None, event_prefix="x", log=_Log(), queue_max=0)
    with pytest.raises(ValueError, match="drop_log_every"):
        ThreadedPublisher(None, event_prefix="x", log=_Log(), drop_log_every=0)


def test_no_factory_is_the_disabled_publisher() -> None:
    log = _Log()
    p = ThreadedPublisher(None, event_prefix="x", log=log)
    assert p.enabled is False
    p.start()
    p.publish("a.b", b"{}")
    p.stop()
    assert p._thread is None
    assert p.stats() == PublishStats(enabled=False, published=0, dropped=0, queued=0)
    assert log.rows == []


def test_publish_before_start_is_a_silent_no_op() -> None:
    p = ThreadedPublisher(_connects(), event_prefix="x", log=_Log())
    assert p.enabled is True
    p.publish("a.b", b"{}")
    assert (p.published, p.dropped) == (0, 0)


def test_messages_reach_the_wire_in_order_and_stop_closes_the_connection() -> None:
    conn, log = _Conn(), _Log()
    p = _started(ThreadedPublisher(_connects(conn), event_prefix="x", log=log))
    p.start()  # idempotent: one thread
    for i in range(3):
        p.publish(f"s.{i}", bytes([i]))
    _until(lambda: p.published == 3)
    p.stop()
    assert conn.sent == [("s.0", b"\x00"), ("s.1", b"\x01"), ("s.2", b"\x02")]
    assert conn.closed
    assert p.stats() == PublishStats(enabled=True, published=3, dropped=0, queued=0)
    assert log.rows == [("x_connected", {})]


def test_a_full_queue_drops_and_counts_and_stop_counts_what_was_left() -> None:
    conn, log = _Conn(block=True), _Log()
    p = _started(ThreadedPublisher(_connects(conn), event_prefix="x", log=log, queue_max=1, drop_log_every=2))
    p.publish("s", b"1")  # taken off the queue, held by the blocked publish
    _until(lambda: conn.calls == 1)
    for body in (b"2", b"3", b"4", b"5"):  # 2 fills the queue; 3, 4, 5 are dropped
        p.publish("s", body)
    _until(lambda: p.dropped == 3)
    assert p.stats().queued == 1
    p.stop()  # the message in hand and the one queued are lost too, and counted
    assert p.dropped == 5 and p.published == 0
    assert log.rows == [
        ("x_connected", {}),
        ("x_dropping", {"dropped": 1}),
        ("x_dropping", {"dropped": 3}),
        ("x_dropping", {"dropped": 5}),
    ]


def test_a_failed_link_drops_the_message_in_hand_and_reconnects() -> None:
    bad, good, log = _Conn(fail_publish=True, fail_close=True), _Conn(), _Log()
    connect = _connects(ConnectionRefusedError("down"), bad, good)
    p = _started(ThreadedPublisher(connect, event_prefix="x", log=log, retry_s=0.0, drop_log_every=1))
    _until(lambda: len(log.rows) == 2)  # refused, then connected to `bad`
    p.publish("s", b"lost")
    _until(lambda: len(log.rows) == 5)
    p.publish("s", b"kept")
    _until(lambda: p.published == 1)
    p.stop()
    assert good.sent == [("s", b"kept")] and bad.closed and good.closed
    assert p.dropped == 1
    assert log.rows == [
        ("x_reconnect", {"err": "down"}),
        ("x_connected", {}),
        ("x_dropping", {"dropped": 1}),
        ("x_reconnect", {"err": "link dropped"}),
        ("x_connected", {}),
    ]


def test_a_publish_before_the_loop_is_up_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    release, log = threading.Event(), _Log()
    p = ThreadedPublisher(_connects(), event_prefix="x", log=log, drop_log_every=1)
    monkeypatch.setattr(p, "_run", release.wait)
    p.start()
    p.publish("s", b"early")
    release.set()
    assert p.dropped == 1
    assert log.rows == [("x_dropping", {"dropped": 1})]


def test_stop_before_the_loop_is_up_ends_the_thread_and_a_late_publish_is_counted() -> None:
    p = ThreadedPublisher(_connects(), event_prefix="x", log=_Log())
    p.stop()  # before start: nothing to cancel, nothing to join
    p.start()  # the loop sees the stop flag and returns at once
    assert p._thread is not None
    p._thread.join(5.0)
    assert not p._thread.is_alive()
    p.publish("s", b"late")  # the loop is closed: counted, never raised
    p.stop()  # a second stop on a closed loop is quiet
    assert p.dropped == 1 and p.published == 0
