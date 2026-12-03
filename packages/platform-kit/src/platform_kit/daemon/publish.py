"""A best-effort side publisher for a SYNC, latency-sensitive caller: hand a message over and never
wait for the wire. Extra `[daemon]`: tenacity is the reconnect policy.

    ThreadedPublisher   its own asyncio loop on a daemon thread, fed through a BOUNDED queue;
                        `publish(subject, payload)` never blocks and never raises, and a message
                        that cannot be queued is DROPPED AND COUNTED, never waited on

The publisher is a COPY beside an authoritative write the caller already made: a slow or dead
server must cost the caller nothing, so backpressure is converted into a count. The subject and the
payload bytes are the caller's (encode with whatever the consumer reads); so is the connection
factory, already bound to its address and client options (`functools.partial(nats.connect, url,
max_reconnect_attempts=-1)`): this module imports no driver. A factory of `None` is the disabled
publisher -- `start()` spawns nothing and `publish()` is a no-op, so a caller wires it
unconditionally and an unset address leaves the caller byte-identical to having none.

Checked first: nats-py itself. Its `publish` is a coroutine (a sync caller still needs a loop of
its own) and its pending buffer, when full while disconnected, RAISES `OutboundBufferLimitError`
rather than dropping; a sync bounded-drop hand-over is what is added here.

What fails silently here: copies that never reach the wire. Every one is counted in `dropped` (a
full queue, a publish before the loop is up, a message in hand when the link failed); the caller
puts `stats()` on a line or a row something outside the process reads. The log EVENT NAMES are an
interface: `<event_prefix>_connected` once per connect, `<event_prefix>_reconnect` (with `err`) on
every drop of the link, `<event_prefix>_dropping` (with `dropped`) on the first drop and every
`drop_log_every` after -- loud, but never per message.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from tenacity import AsyncRetrying, retry_if_exception_type, stop_never, wait_fixed

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from platform_kit.daemon.cadence import EventLog

QUEUE_MAX = 2000
RETRY_S = 3.0
DROP_LOG_EVERY = 1000


class PublishConnection(Protocol):
    """The slice of a NATS client a publisher holds."""

    async def publish(self, subject: str, payload: bytes) -> object: ...

    async def close(self) -> object: ...


@dataclass(frozen=True, slots=True)
class PublishStats:
    """One read of the counters. `enabled` False = a factory of None (nothing will ever publish)."""

    enabled: bool
    published: int
    dropped: int
    queued: int


class ThreadedPublisher:
    """Sync-callable, thread-backed publisher. `publish()` never blocks and never raises."""

    def __init__(
        self,
        connect: Callable[[], Awaitable[PublishConnection]] | None,
        *,
        event_prefix: str,
        log: EventLog,
        queue_max: int = QUEUE_MAX,
        retry_s: float = RETRY_S,
        drop_log_every: int = DROP_LOG_EVERY,
        thread_name: str = "publisher",
    ) -> None:
        if queue_max < 1 or drop_log_every < 1:
            raise ValueError("queue_max and drop_log_every must be >= 1")
        self._connect = connect
        self._prefix = event_prefix
        self._log = log
        self._queue_max = queue_max
        self._retry_s = retry_s
        self._drop_log_every = drop_log_every
        self._thread_name = thread_name
        self._count_lock = threading.Lock()
        self._published = 0
        self._dropped = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[tuple[str, bytes]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

    @property
    def enabled(self) -> bool:
        return self._connect is not None

    @property
    def published(self) -> int:
        return self._published

    @property
    def dropped(self) -> int:
        return self._dropped

    def stats(self) -> PublishStats:
        q = self._queue
        return PublishStats(self.enabled, self._published, self._dropped, q.qsize() if q is not None else 0)

    def start(self) -> None:
        """Idempotent; spawns the loop thread only when enabled."""
        if self._connect is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name=self._thread_name, daemon=True)
        self._thread.start()

    def publish(self, subject: str, payload: bytes) -> None:
        """Hand one message to the loop thread. Drop-on-full, a no-op when disabled or not started."""
        if self._thread is None:
            return
        loop, q = self._loop, self._queue
        if loop is None or q is None:  # started, loop not up yet: the copy is lost, so count it
            self._drop()
            return

        def _put() -> None:
            try:
                q.put_nowait((subject, payload))
            except asyncio.QueueFull:
                self._drop()

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:  # the loop closed under us (stop): the copy is expendable, not invisible
            self._drop()

    def stop(self, timeout: float = 5.0) -> None:
        """Cancel the loop thread and wait for it. Messages still queued are counted as dropped."""
        self._stopping.set()  # before reading the task: either stop sees it, or _main sees the flag
        loop, task, thread = self._loop, self._task, self._thread
        if loop is not None and task is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(task.cancel)
        if thread is not None:
            thread.join(timeout)

    def _drop(self) -> None:
        with self._count_lock:
            self._dropped += 1
            n = self._dropped
        if n % self._drop_log_every == 1 or self._drop_log_every == 1:
            self._log.warning(f"{self._prefix}_dropping", dropped=n)

    def _run(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(self._main())

    async def _main(self) -> None:
        self._queue = asyncio.Queue(maxsize=self._queue_max)
        self._task = asyncio.current_task()
        self._loop = asyncio.get_running_loop()
        if self._stopping.is_set():
            return
        try:
            await self._pump()  # returns never: it retries every Exception, so it ends by cancellation
        except asyncio.CancelledError:
            for _ in range(self._queue.qsize()):
                self._drop()
            raise

    async def _pump(self) -> None:
        connect = self._connect
        assert connect is not None  # start() spawns no thread without one
        q = self._queue
        assert q is not None
        forever = AsyncRetrying(
            retry=retry_if_exception_type(Exception), stop=stop_never, wait=wait_fixed(self._retry_s)
        )
        async for attempt in forever:
            with attempt:
                conn: PublishConnection | None = None
                try:
                    conn = await connect()
                    self._log.info(f"{self._prefix}_connected")
                    while True:
                        subject, payload = await q.get()
                        try:
                            await conn.publish(subject, payload)
                        except BaseException:
                            self._drop()  # the message in hand is gone with the link
                            raise
                        with self._count_lock:
                            self._published += 1
                except Exception as exc:
                    self._log.warning(f"{self._prefix}_reconnect", err=str(exc))
                    raise
                finally:
                    if conn is not None:
                        with contextlib.suppress(Exception):
                            await conn.close()
