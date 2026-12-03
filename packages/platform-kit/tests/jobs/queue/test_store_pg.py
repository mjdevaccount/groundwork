"""JobStore, GateStore and StepJournal against a REAL Postgres: a faked store proves the caller,
never the statement."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from platform_kit.jobs.queue.gate import plane
from platform_kit.jobs.queue.heartbeat import DbapiWriter
from platform_kit.jobs.queue.journal import StepJournal
from platform_kit.jobs.queue.store import COLUMNS, GateStore, JobStore, ddl

from ...pg import dsn, scratch_schema
from .rig import Tel, age_heartbeat, broken_sessions, hold_gate, row, tables


def test_names_are_validated_and_ddl_is_only_what_was_named() -> None:
    with pytest.raises(ValueError, match="job table"):
        JobStore(None, "Jobs")
    with pytest.raises(ValueError, match="gate table"):
        JobStore(None, "app.jobs", gate_table="gate")
    with pytest.raises(ValueError, match="step journal table"):
        StepJournal(broken_sessions(), "steps")
    assert len(ddl("app.jobs")) == 2 and "finalized_at::text" in COLUMNS


async def test_claim_is_fifo_by_lane_and_stamps_the_attempt() -> None:
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", gate_table=f"{schema}.gate", trace_id=lambda: "tr")
            a = await st.create("heavy", args={"x": 1}, total=4, max_attempts=2)
            b = await st.create("light")
            await s.commit()
            assert await st.claim_next(worker_id="w", kinds=["light"]) is not None
            got = await st.claim_next(worker_id="w")
            await s.commit()
        assert got is not None and got["id"] == a and got["args"] == {"x": 1} and got["trace_id"] == "tr"
        assert got["status"] == "running" and got["attempts"] == 1 and got["started_at"] is not None
        r = await row(maker, schema, b)
        assert r["status"] == "running" and r["worker_id"] == "w"
        async with maker() as s:
            assert await JobStore(s, f"{schema}.jobs").claim_next(worker_id="w") is None


async def test_every_door_into_running_honours_the_gate() -> None:
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", gate_table=f"{schema}.gate")
            jid = await st.create("k")
            await s.commit()
        await hold_gate(maker, schema)
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", gate_table=f"{schema}.gate")
            assert await st.claim_next(worker_id="w") is None
            assert await st.start(jid, worker_id="w") is False
            assert await st.open_running("bg", args={}, idem_key="bg", worker_id="w") == (None, False, None)
            gs = await GateStore(s, f"{schema}.gate", table=f"{schema}.jobs").state()
            assert gs is not None and gs.effective and gs.queued == 1 and gs.running == 0
            verdict = await plane(s, lambda sess: GateStore(sess, f"{schema}.gate", table=f"{schema}.jobs").state())
            assert verdict["status"] == "maintenance"
        # the lease lapses: claiming resumes by itself, and the verdict names the lapse
        await hold_gate(maker, schema, minutes=-1)
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", gate_table=f"{schema}.gate")
            assert await st.start(jid, worker_id="w", total=9) is True
            await s.commit()
            gs = await GateStore(s, f"{schema}.gate", table=f"{schema}.jobs").state()
            assert gs is not None and gs.active and not gs.effective
        assert (await row(maker, schema, jid))["total"] == 9


async def test_open_running_is_single_flight_per_key() -> None:
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs")  # no gate table at all
            jid, created, args = await st.open_running("bg", args={"p": 1}, idem_key="bg", worker_id="w")
            again = await st.open_running("bg", args={"p": 2}, idem_key="bg", worker_id="w")
            await s.commit()
        assert created and args == {"p": 1} and again == (jid, False, {"p": 1})
        r = await row(maker, schema, jid or 0)
        assert (r["status"], r["max_attempts"], r["attempts"]) == ("running", 1, 1)


async def test_progress_returns_the_cancel_flag_and_finalizers_close_the_row() -> None:
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", trace_id=lambda: None)
            a, b, c = (await st.create("k"), await st.create("k"), await st.create("k"))
            assert await st.claim_next(worker_id="w") is not None
            assert await st.report(a, step=1, total=4, phase="p1", eta_seconds=30) is False
            assert await st.report(a, step=2) is False
            assert await st.request_cancel(a) is True
            assert await st.report(a, step=3, total=0) is True
            await st.heartbeat(a, peak_rss_bytes=500)
            await st.heartbeat(a, peak_rss_bytes=0)
            await st.stamp_exec_trace(a)  # no trace: writes nothing
            await st.stamp_exec_trace(0)
            await st.mark_canceled(a)
            await st.finish(b, result={"n": 1})
            await st.finish(c)
            assert await st.request_cancel(b) is False
            await s.commit()
            got = await st.get(a)
            assert got is not None and (got["phase"], got["progress"], got["step"], got["total"]) == ("p1", 0.25, 3, 0)
            assert await st.get(10_000) is None
        r = await row(maker, schema, a)
        assert r["status"] == "canceled" and r["peak_rss_bytes"] is None  # canceling: not 'running' any more
        assert (await row(maker, schema, b))["result"] == {"n": 1}
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs", trace_id=lambda: "exec")
            d = await st.create("k")
            await st.claim_next(worker_id="w")
            await st.heartbeat(d, peak_rss_bytes=700)
            await st.heartbeat(d, peak_rss_bytes=300)  # GREATEST: the peak survives a smaller reading
            await st.stamp_exec_trace(d)
            await st.fail(d, error="x" * 5000)
            await s.commit()
            recent = await st.recent(limit=2)
        r = await row(maker, schema, d)
        assert r["peak_rss_bytes"] == 700 and r["exec_trace_id"] == "exec" and len(r["error"]) == 4000
        assert len(recent) == 2 and recent[0]["id"] == d


async def test_reap_requeues_while_attempts_remain_then_fails() -> None:
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs")
            retry = await st.create("k", max_attempts=2)
            await st.claim_next(worker_id="w")
            await s.commit()
        await age_heartbeat(maker, schema, retry)
        async with maker() as s:
            assert await JobStore(s, f"{schema}.jobs").reap_stalled(max_age_s=120) == {"requeued": 1, "failed": 0}
            await s.commit()
        r = await row(maker, schema, retry)
        assert r["status"] == "queued" and r["started_at"] is None and r["error"].startswith("stalled: no heartbeat")
        async with maker() as s:
            await JobStore(s, f"{schema}.jobs").claim_next(worker_id="w")
            await s.commit()
        await age_heartbeat(maker, schema, retry)
        async with maker() as s:
            assert await JobStore(s, f"{schema}.jobs").reap_stalled(max_age_s=120) == {"requeued": 0, "failed": 1}
            await s.commit()
        assert (await row(maker, schema, retry))["error"] == "stalled: no heartbeat"


async def test_gate_state_is_none_without_its_row() -> None:
    async with scratch_schema() as (maker, schema), maker() as s:
        for stmt in ddl(f"{schema}.jobs", gate_table=f"{schema}.gate"):
            await s.execute(text(stmt))
        assert await GateStore(s, f"{schema}.gate", table=f"{schema}.jobs").state() is None


async def test_journal_skips_what_finished_and_reruns_what_raised() -> None:
    async with tables() as (maker, schema):
        tel = Tel()
        j = StepJournal(maker, f"{schema}.steps", hooks=tel.hooks())
        async with maker() as s:
            jid = await JobStore(s, f"{schema}.jobs").create("k")
            await s.execute(
                text(f"INSERT INTO {schema}.steps (job_id, step_key, status) VALUES (:j, 'started', 'running')"),
                {"j": jid},
            )
            await s.commit()
        ran: list[str] = []
        async with j.step(jid, "a") as todo:
            assert todo
            ran.append("a")
        with pytest.raises(RuntimeError):
            async with j.step(jid, "b") as todo:
                raise RuntimeError("step died")
        done = await j.completed(jid)
        assert done == {"a"}  # 'b' raised; 'started' is not a terminal state
        async with j.step(jid, "a", done=done) as todo:
            assert not todo
        async with j.step(None, "x") as todo:
            assert todo
        await j.mark_done(jid, "a", attempt=3, result={"r": 1})  # the FIRST completion stays
        async with maker() as s:
            att = (await s.execute(text(f"SELECT attempt FROM {schema}.steps WHERE step_key='a'"))).scalar()
        assert att == 1 and "job_step_skipped" in tel.log.events()


async def test_journal_fails_open_and_marks_the_run_degraded() -> None:
    tel = Tel()
    j = StepJournal(broken_sessions(), "app.steps", hooks=tel.hooks())
    assert await j.completed(1) == set()
    await j.mark_done(1, "a")
    assert tel.log.events() == ["job_journal_unreadable", "job_journal_write_failed"] and len(tel.degraded) == 2
    async with StepJournal(broken_sessions(), "app.steps").step(1, "a") as todo:  # default hooks
        assert todo


async def test_a_dbapi_beat_lands_and_never_holds_the_row_on_a_non_autocommit_connection() -> None:
    psycopg2 = pytest.importorskip("psycopg2")
    async with tables() as (maker, schema):
        async with maker() as s:
            st = JobStore(s, f"{schema}.jobs")
            jid = await st.create("k")
            await st.claim_next(worker_id="w")
            await s.commit()
        url = dsn().replace("postgresql+asyncpg://", "postgresql://", 1)
        w = DbapiWriter(lambda: psycopg2.connect(url, connect_timeout=10), f"{schema}.jobs")  # NOT autocommit
        try:
            w.beat(jid, 900)
            async with maker() as s:  # the handler's next progress write must not wait on the beat's lock
                await s.execute(text("SET LOCAL lock_timeout = '2s'"))
                assert await JobStore(s, f"{schema}.jobs").report(jid, step=1) is False
                await s.commit()
        finally:
            w.close()
        assert (await row(maker, schema, jid))["peak_rss_bytes"] == 900
