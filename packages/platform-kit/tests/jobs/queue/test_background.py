"""Accept-then-run over a real Postgres: the id at once, the verdict on the row, single-flight."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from platform_kit.jobs.queue.background import BackgroundRuns, GateHeld, OtherRunOpen, Progress
from platform_kit.jobs.queue.heartbeat import Heartbeat

from .rig import Rec, Tel, age_heartbeat, hold_gate, queue, row, tables


class _W:
    def beat(self, job_id: int, peak_rss_bytes: int) -> None:
        return None

    def close(self) -> None:
        return None


def _beat(job_id: int, kind: str) -> Heartbeat:
    return Heartbeat(job_id, kind, writer=_W(), heartbeat_s=0.01, sample_s=0.01).start()


def _no_beat(job_id: int, kind: str) -> Heartbeat:
    raise RuntimeError("no thread")


async def _settle(runs: BackgroundRuns) -> None:
    for _ in range(500):
        if not runs.live:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background run never finished")  # pragma: no cover


async def test_accept_answers_at_once_and_the_row_carries_the_verdict() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        tel.current = Rec(name="request")
        q = queue(maker, schema, tel)
        runs = BackgroundRuns(q, beat=_beat, kind_prefix="run:", expect_s=lambda kind: 0.0, overran_event="ran_long")
        release = asyncio.Event()

        async def work(p: Progress) -> dict[str, Any]:
            await p.report(1, 2, "fetch")
            await release.wait()
            return {"rows": 7}

        a = await runs.accept("pull", {"d": 1}, work)
        assert a.kind == "pull" and not a.joined and tel.current.notes == {"accepted_job": a.job_id, "joined": False}
        joined = await runs.accept("pull", {"d": 1}, work)
        assert joined.joined and joined.job_id == a.job_id
        with pytest.raises(OtherRunOpen) as other:
            await runs.accept("pull", {"d": 2}, work)
        assert other.value.job_id == a.job_id and other.value.open_args == {"d": 1}
        assert "already running" in str(other.value)
        release.set()
        await _settle(runs)
        r = await row(maker, schema, a.job_id)
        assert (r["status"], r["kind"], r["result"], r["phase"]) == ("succeeded", "run:pull", {"rows": 7}, "fetch")
        unit = next(u for u in tel.units if u.name == "pull")
        assert unit.notes["overran"] is True and "ran_long" in tel.log.events()


async def test_a_failed_an_interrupted_and_an_unbeatable_run_all_fail_the_row() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel)
        runs = BackgroundRuns(q, beat=_beat)

        async def boom(p: Progress) -> dict[str, Any]:
            raise ValueError("bad")

        a = await runs.accept("boom", {}, boom)
        await _settle(runs)
        assert (await row(maker, schema, a.job_id))["error"] == "ValueError: bad"

        async def forever(p: Progress) -> dict[str, Any]:
            await asyncio.sleep(60)
            return {}  # pragma: no cover

        b = await runs.accept("forever", {}, forever)
        await asyncio.sleep(0.05)
        for t in list(runs.live):
            t.cancel()
        await asyncio.gather(*runs.live, return_exceptions=True)
        assert (await row(maker, schema, b.job_id))["error"] == "interrupted: the service stopped mid-run"

        no_beat = BackgroundRuns(q, beat=_no_beat)
        c = await no_beat.accept("x", {}, boom)
        await _settle(no_beat)
        assert "heartbeat thread could not start" in (await row(maker, schema, c.job_id))["error"]
        assert [u.failed for u in tel.units] == [["ValueError: bad"], ["interrupted: service shutdown"],
                                                 ["heartbeat thread could not start; run not attempted"]]  # fmt: skip


async def test_a_held_gate_refuses_and_a_dead_run_is_reaped_not_joined() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel)
        runs = BackgroundRuns(q, beat=_beat, kind_prefix="run:")

        async def quick(p: Progress) -> dict[str, Any]:
            return {}

        async with maker() as s:  # a run whose process died: open, and nobody beats it
            dead, _, _ = await q.store(s).open_running("run:pull", args={}, idem_key="run:pull", worker_id="gone")
            await s.commit()
        await age_heartbeat(maker, schema, dead or 0)
        fresh = await runs.accept("pull", {}, quick)
        assert fresh.job_id != dead and not fresh.joined
        assert (await row(maker, schema, dead or 0))["error"] == "stalled: no heartbeat"
        assert "background_run_reaped_stalled" in tel.log.events()
        await _settle(runs)
        await hold_gate(maker, schema)
        with pytest.raises(GateHeld):
            await runs.accept("pull", {}, quick)


async def test_progress_from_a_thread_is_throttled_and_the_last_step_always_writes() -> None:
    async with tables() as (maker, schema):
        q = queue(maker, schema, Tel())
        jid = await q.enqueue("k")
        loop = asyncio.get_running_loop()
        now = [0.0]
        p = Progress(q, jid, loop, every_s=10.0, clock=lambda: now[0])

        async def step_is(n: int) -> bool:
            for _ in range(200):
                if (await row(maker, schema, jid))["step"] == n:
                    return True
                await asyncio.sleep(0.01)
            return False  # pragma: no cover

        await asyncio.to_thread(p.from_thread, 1, 3)  # the first always writes
        assert await step_is(1)
        now[0] = 1.0
        await asyncio.to_thread(p.from_thread, 2, 3)  # throttled
        await asyncio.sleep(0.05)
        assert (await row(maker, schema, jid))["step"] == 1
        await asyncio.to_thread(p.from_thread, 3, 3)  # the final step always writes
        assert await step_is(3)
