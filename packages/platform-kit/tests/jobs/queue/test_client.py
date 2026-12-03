"""JobQueue over a real Postgres, its fail postures over a dead one, and the phase clock."""

from __future__ import annotations

import pytest

from platform_kit.jobs.queue import JobCanceled, JobEnqueueFailed
from platform_kit.jobs.queue.client import JobQueue, PhaseClock

from .rig import Tel, broken_sessions, queue, row, tables


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_phase_clock_banks_time_against_the_phase_that_ended() -> None:
    c = _Clock()
    pc = PhaseClock(c)
    pc.accumulate(0, "a")  # untracked
    pc.accumulate(1, None)
    assert pc.get(1) is None and pc.take(1) is None
    pc.accumulate(1, "a")
    c.t = 1.0
    pc.accumulate(1, "a")  # same phase: nothing banked
    c.t = 2.0
    pc.accumulate(1, "b")
    c.t = 2.5
    pc.accumulate(1, "a")
    c.t = 3.0
    assert pc.take(1) == {"a": 2500, "b": 500}
    pc._phases[2] = (None, 0.0, {})  # an entry whose phase was never named: nothing to close
    assert pc.take(2) is None
    pc._phases[3] = (None, 0.0, {})
    pc.accumulate(3, "a")  # nothing banked against the unnamed phase; 'a' opens at zero
    assert pc.take(3) == {"a": 0}


async def test_enqueue_report_checkpoint_finalize_and_read() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        q = queue(maker, schema, tel, retry_safe=["safe"], retry_attempts=3)
        assert (q.default_attempts("safe"), q.default_attempts("other")) == (3, 1)
        a = await q.enqueue("safe", args={"x": 1}, total=2)
        b = await q.enqueue("other", max_attempts=5)
        assert (await row(maker, schema, a))["max_attempts"] == 3
        assert (await row(maker, schema, b))["max_attempts"] == 5
        assert (await row(maker, schema, a))["trace_id"] == "trace-1"
        await q.checkpoint(a, step=1, total=2, phase="load")
        assert await q.report(0, step=1) is False
        assert await q.request_cancel(a) is True
        with pytest.raises(JobCanceled, match="stop here"):
            await q.checkpoint(a, step=2, phase="grade", msg="stop here")
        with pytest.raises(JobCanceled) as bare:
            await q.checkpoint(a, step=2)
        assert str(bare.value) == ""
        assert set(q.take_phase_ms(a) or {}) == {"load", "grade"}
        await q.cancel(a)
        await q.finish(b, result={"n": 2})
        c = await q.enqueue("other")
        await q.fail(c, error="boom")
        await q.fail(0, error="ignored")
        assert (await q.get(c) or {})["status"] == "failed" and await q.get(999) is None
        assert [j["id"] for j in await q.recent(10)] == [c, b, a]
        assert await q.reap_stalled(120) == {"requeued": 0, "failed": 0}


async def test_a_dead_database_raises_on_enqueue_and_never_on_progress() -> None:
    tel = Tel()
    q = JobQueue(broken_sessions(), "app.jobs", worker_id="w", hooks=tel.hooks())
    with pytest.raises(JobEnqueueFailed, match="could not queue k"):
        await q.enqueue("k")
    assert await q.report(1, step=1) is False
    await q.checkpoint(1, step=1)
    await q.finish(1)
    assert tel.log.events() == ["job_enqueue_failed", "job_report_failed", "job_report_failed", "job_finalize_failed"]


def test_queue_defaults_and_name_validation() -> None:
    q = JobQueue(broken_sessions(), "app.jobs", worker_id="w")
    assert q.gate_table is None and q.retry_safe == frozenset() and q.store(None).table == "app.jobs"
    with pytest.raises(ValueError, match="gate table"):
        JobQueue(broken_sessions(), "app.jobs", worker_id="w", gate_table="nope")
    with pytest.raises(ValueError, match="at least two beats"):
        JobQueue(broken_sessions(), "app.jobs", worker_id="w", stall_s=50, heartbeat_s=30.0)
    assert (q.stall_s, q.heartbeat_s) == (120, 30.0)
