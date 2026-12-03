"""The worker loop over a real Postgres: claim, run, finalize by outcome, beat, reap."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
from typing import Any

from platform_kit.jobs.queue import Hooks, JobCanceled, KindRegistry
from platform_kit.jobs.queue.client import JobQueue
from platform_kit.jobs.queue.heartbeat import Heartbeat
from platform_kit.jobs.queue.worker import Worker, queue_wait_ms

from .rig import Tel, age_heartbeat, broken_sessions, queue, row, tables


class _NullWriter:
    def __init__(self) -> None:
        self.closes = 0

    def beat(self, job_id: int, peak_rss_bytes: int) -> None:
        return None

    def close(self) -> None:
        self.closes += 1


def _beat(failures: int = 1) -> Any:
    def start(job_id: int, kind: str) -> Heartbeat:
        hb = Heartbeat(job_id, kind, writer=_NullWriter(), heartbeat_s=0.01, sample_s=0.01).start()
        hb.write_failures = failures  # what the worker carries onto the unit at stop
        return hb

    return start


def _no_beat(job_id: int, kind: str) -> Heartbeat:
    raise RuntimeError("cannot start a thread")


def test_queue_wait_is_measured_or_absent_never_zero() -> None:
    now = dt.datetime(2026, 1, 1, 0, 0, 3, tzinfo=dt.UTC)
    assert queue_wait_ms("2026-01-01 00:00:00+00:00", now=now) == 3000
    assert queue_wait_ms("2026-01-01T00:00:00", now=now) == 3000  # naive = UTC
    assert queue_wait_ms("2026-01-01T00:00:09+00:00", now=now) == 0
    assert queue_wait_ms(None) is None and queue_wait_ms("yesterday") is None
    assert queue_wait_ms("2020-01-01T00:00:00+00:00") is not None


async def test_each_outcome_finalizes_the_row_and_states_itself_on_the_unit() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel)
        reg = KindRegistry()

        @reg.register("ok")
        async def ok(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            await q.checkpoint(job_id, step=1, total=1, phase="only")
            return {"args": args}

        @reg.register("plain")
        async def plain(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            return None

        @reg.register("boom")
        async def boom(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            raise ValueError("bad input")

        @reg.register("stop")
        async def stop(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            raise JobCanceled

        ids = {k: await q.enqueue(k, args={"k": k}) for k in ("ok", "plain", "boom", "stop", "nobody")}
        w = Worker(q, reg, beat=_beat())
        for _ in ids:
            assert await w.claim_one() is True
        assert await w.claim_one() is False
        status = {k: (await row(maker, schema, j))["status"] for k, j in ids.items()}
        assert status == {"ok": "succeeded", "plain": "succeeded", "boom": "failed", "stop": "canceled",
                          "nobody": "failed"}  # fmt: skip
        assert (await row(maker, schema, ids["ok"]))["result"] == {"args": {"k": "ok"}}
        assert (await row(maker, schema, ids["nobody"]))["error"] == "no handler registered for kind=nobody"
        units = {u.name: u for u in tel.units}
        assert units["ok"].ref == f"{schema}.jobs:{ids['ok']}" and units["ok"].attrs["job.kind"] == "ok"
        assert "queue_wait_ms" in units["ok"].notes and set(units["ok"].notes["phase_ms"]) == {"only"}
        assert units["ok"].notes["heartbeat.write_failures"] == 1 and not units["ok"].failed
        assert units["boom"].failed == ["bad input"] and units["stop"].canceled and units["nobody"].failed
        assert [t for _, t in tel.failures] == [None, "no_handler"]
        assert (await row(maker, schema, ids["ok"]))["exec_trace_id"] == "trace-1"
        assert {"job_done", "job_failed", "job_canceled", "job_no_handler"} <= set(tel.log.events())
        clean = await q.enqueue("plain")
        assert await Worker(q, reg, beat=_beat(failures=0)).claim_one()
        assert "heartbeat.write_failures" not in tel.units[-1].notes  # a clean beat notes nothing
        assert (await row(maker, schema, clean))["status"] == "succeeded"


async def test_a_heartbeat_that_cannot_start_falls_back_to_the_loop_ticker() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel)
        reg = KindRegistry()
        jid = await q.enqueue("slow")

        @reg.register("slow")
        async def slow(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            await asyncio.sleep(0.15)
            return {}

        readings = iter([(90, 100)])
        w = Worker(q, reg, beat=_no_beat, heartbeat_s=0.04, sample_s=0.02, sample=lambda: next(readings, None))
        assert await w.claim_one()
        assert tel.units[0].notes["heartbeat.mode"].startswith("asyncio-ticker")
        r = await row(maker, schema, jid)
        assert r["status"] == "succeeded" and r["peak_rss_bytes"] == 90
        assert {"heartbeat_thread_start_failed", "job_memory_pressure"} <= set(tel.log.events())


async def test_a_ticker_write_that_fails_is_logged_and_the_job_still_finishes() -> None:
    tel = Tel()
    q = JobQueue(broken_sessions(), "app.jobs", worker_id="w", hooks=tel.hooks())
    w = Worker(q, KindRegistry(), beat=_no_beat, heartbeat_s=0.01, sample_s=0.01, sample=lambda: None)
    task = asyncio.create_task(w._ticker(1, "k"))
    await asyncio.sleep(0.08)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert "heartbeat_tick_failed" in tel.log.events()


async def test_run_waits_reaps_claims_and_stops() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel)
        reg = KindRegistry()
        ran: list[int] = []

        @reg.register("k")
        async def k(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
            ran.append(job_id)
            return None

        orphan = await q.enqueue("k", max_attempts=2)
        async with maker() as s:
            await q.store(s).claim_next(worker_id="dead")
            await s.commit()
        await age_heartbeat(maker, schema, orphan)
        ready: list[bool] = []

        async def wait_ready() -> None:
            ready.append(True)

        stop = asyncio.Event()
        w = Worker(q, reg, beat=_beat(), kinds=["k"], poll_s=0.01, reap_every_s=0.0, ready=wait_ready)
        runner = asyncio.create_task(w.run(stop))
        for _ in range(500):
            if ran:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # idle: the periodic reap runs too
        stop.set()
        await runner
        assert ready == [True] and ran == [orphan]
        assert (await row(maker, schema, orphan))["attempts"] == 2
        events = tel.log.events()
        assert events[0] == "jobs_worker_start" and events[-1] == "jobs_worker_stop"
        assert "reaped_stalled_jobs" in events


async def test_a_loop_error_and_a_failed_reap_never_stop_the_worker() -> None:
    tel = Tel()
    q = JobQueue(broken_sessions(), "app.jobs", worker_id="w", hooks=tel.hooks())
    stop = asyncio.Event()
    w = Worker(q, KindRegistry(), beat=_beat(), poll_s=0.01)  # the periodic reap is not due yet
    assert await w.reap() is None
    runner = asyncio.create_task(w.run(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await runner
    assert {"worker_loop_error", "reap_failed"} <= set(tel.log.events())


async def test_an_exec_trace_stamp_that_fails_never_fails_the_job() -> None:
    tel = Tel()
    q = JobQueue(broken_sessions(), "app.jobs", worker_id="w", hooks=Hooks(log=tel.log))
    await Worker(q, KindRegistry(), beat=_beat())._stamp_exec_trace(5)
    assert tel.log.events() == ["exec_trace_stamp_failed"]
