"""SharedProducers: N readers share ONE producer; a fresh key's first read waits for the first build;
a raising build keeps the last value and is counted; a None build is counted; an idle producer
retires itself and a later read starts a new one."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from platform_kit.daemon.producers import ProducerStats, SharedProducers


class _Log:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, /, **kw: Any) -> None:
        self.rows.append((event, kw))

    warning = info
    error = info


def _producers(log: _Log, **kw: Any) -> SharedProducers[tuple[str, str], int]:
    return SharedProducers(
        log=log, build_failed_event="build_failed", refresh_failed_event="refresh_failed",
        fields=lambda k: {"topic": k[1], "key": k[0]}, **kw,
    )  # fmt: skip


async def test_readers_share_one_producer_and_the_first_read_waits_for_the_first_build() -> None:
    calls = 0

    async def build() -> int:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return calls

    sp = _producers(_Log(), poll_s=0.005)
    got = await asyncio.gather(*(sp.get(("k1", "t"), build, 60.0) for _ in range(5)))
    assert got == [1] * 5 and calls == 1
    assert await sp.get(("k1", "t"), build, 60.0) == 1  # warm: no wait, no rebuild
    assert sp.stats() == ProducerStats(running=1, build_failures=0, empty_builds=0)
    sp.clear()
    assert sp.stats().running == 0


async def test_a_raising_build_keeps_the_last_value_and_is_counted() -> None:
    script: list[Any] = [7, RuntimeError("db gone"), None]
    landed = asyncio.Event()

    async def build() -> int | None:
        nxt = script.pop(0) if script else None
        if not script:
            landed.set()
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    log = _Log()
    sp = _producers(log, poll_s=0.001)
    assert await sp.get(("k1", "t"), build, 0.001) == 7
    await asyncio.wait_for(landed.wait(), 1)
    await asyncio.sleep(0.01)
    stats = sp.stats()
    assert stats.build_failures == 1 and stats.empty_builds >= 1
    assert log.rows[0] == ("build_failed", {"err": "db gone", "topic": "t", "key": "k1"})
    sp.clear()


async def test_an_idle_producer_retires_and_a_later_read_starts_a_new_one() -> None:
    builds = 0

    async def build() -> int:
        nonlocal builds
        builds += 1
        return builds

    sp = _producers(_Log(), idle_ttl_s=0.0, poll_s=0.001)
    assert await sp.get(("k1", "t"), build, 0.001) == 1
    for _ in range(100):
        if sp.stats().running == 0:
            break
        await asyncio.sleep(0.005)
    assert sp.stats().running == 0
    assert (await sp.get(("k1", "t"), build, 0.001) or 0) >= 2


async def test_a_slow_first_build_returns_none_after_the_wait() -> None:
    gate = asyncio.Event()

    async def build() -> int:
        await gate.wait()
        return 1

    sp: SharedProducers[str, int] = SharedProducers(
        log=_Log(), build_failed_event="b", refresh_failed_event="r", first_wait_s=0.01,
        poll_s=0.002,
    )  # fmt: skip
    assert await sp.get("k1", build, 60.0) is None
    sp.clear()


async def test_a_finished_producer_is_replaced_and_a_stale_one_is_not_dropped() -> None:
    sp = _producers(_Log(), poll_s=0.001)

    async def one() -> int:
        return 1

    assert await sp.get(("k1", "t"), one, 60.0) == 1
    first = sp._producers[("k1", "t")]
    assert first.task is not None
    first.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first.task

    async def two() -> int:
        return 2

    assert await sp.get(("k1", "t"), two, 60.0) == 2
    assert sp._producers[("k1", "t")] is not first
    sp.clear()


async def test_a_retiring_producer_never_drops_its_replacement() -> None:
    """A retired producer whose key already holds a NEWER producer leaves the newer one alone."""
    sp = _producers(_Log(), idle_ttl_s=0.0, poll_s=0.001)
    release = asyncio.Event()

    async def slow() -> int:
        await release.wait()
        return 1

    task = asyncio.create_task(sp.get(("k1", "t"), slow, 0.001))
    await asyncio.sleep(0.005)
    old = sp._producers[("k1", "t")]
    newer = object()
    sp._producers[("k1", "t")] = newer  # type: ignore[assignment]
    release.set()
    assert old.task is not None
    await asyncio.wait_for(old.task, 1)
    assert sp._producers[("k1", "t")] is newer
    sp._producers.clear()
    await task


async def test_default_fields_name_nothing() -> None:
    log = _Log()
    sp: SharedProducers[str, int] = SharedProducers(
        log=log, build_failed_event="b", refresh_failed_event="r", first_wait_s=0.01, poll_s=0.001
    )
    fired = asyncio.Event()

    async def boom() -> int:
        fired.set()
        raise ValueError("x")

    assert await sp.get("k1", boom, 60.0) is None
    await asyncio.wait_for(fired.wait(), 1)
    assert log.rows[0] == ("b", {"err": "x"})
    sp.clear()


async def test_a_zero_first_wait_returns_at_once_and_clear_skips_a_taskless_producer() -> None:
    from platform_kit.daemon.producers import _Producer

    gate = asyncio.Event()

    async def build() -> int:
        await gate.wait()
        return 1

    sp: SharedProducers[str, int] = SharedProducers(
        log=_Log(), build_failed_event="b", refresh_failed_event="r", first_wait_s=0.0
    )
    assert await sp.get("k1", build, 60.0) is None
    sp._producers["k2"] = _Producer(build, 60.0)  # never started
    sp.clear()
    assert sp.stats().running == 0
