"""WatchdogStateStore.uncovered_failures against a REAL Postgres: which failing triggers no follow-up
job covers. The job table, its kind and the args key are the test's own names -- parameters, not a
schema the kit assumes."""

from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest
from sqlalchemy import text

from platform_kit.watch.state import WatchdogStateStore, ddl

from ..pg import scratch_schema

T0 = dt.datetime(2026, 8, 16, 14, 0, tzinfo=dt.UTC)


async def _tables(maker, schema: str) -> tuple[str, str]:
    state, jobs = f"{schema}.wd_state", f"{schema}.follow_up"
    async with maker() as s:
        await s.execute(text(ddl(state)))
        await s.execute(
            text(
                f"CREATE TABLE {jobs} (kind text NOT NULL, args jsonb NOT NULL DEFAULT '{{}}',"
                " created_at timestamptz NOT NULL)"
            )
        )
        await s.commit()
    return state, jobs


async def _job(session, jobs: str, kind: str, key: str, at: dt.datetime) -> None:
    await session.execute(
        text(f"INSERT INTO {jobs} (kind, args, created_at) VALUES (:k, CAST(:a AS jsonb), :t)"),
        {"k": kind, "a": json.dumps({"trigger": key}), "t": at},
    )


def _ask(repo: WatchdogStateStore, jobs: str, now: dt.datetime = T0):
    return repo.uncovered_failures(
        now=now, jobs_table=jobs, kind="look", key_arg="trigger", cooldown_s=600, lookback_h=24
    )


def test_must_fire_a_failing_watchdog_with_no_job_is_owed_and_a_job_covers_it() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            state, jobs = await _tables(maker, schema)
            async with maker() as session:
                repo = WatchdogStateStore(session, state)
                await repo.record("wd-down", status="down", transitioned=True, paged=True, now=T0)
                await repo.record("wd-ok", status="ok", transitioned=True, paged=False, now=T0)
                await session.commit()
                got = await _ask(repo, jobs)
                assert [(r["watchdog_id"], r["trigger_key"], r["last_status"]) for r in got] == [
                    ("wd-down", "wd-down", "down")
                ]
                # a job of ANOTHER kind does not cover it; one of the asked kind does
                await _job(session, jobs, "other", "wd-down", T0)
                await session.commit()
                assert len(await _ask(repo, jobs)) == 1
                await _job(session, jobs, "look", "wd-down", T0)
                await session.commit()
                assert await _ask(repo, jobs) == []

    asyncio.run(main())


def test_cooldown_window_and_lookback_bound_what_counts() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            state, jobs = await _tables(maker, schema)
            async with maker() as session:
                repo = WatchdogStateStore(session, state)
                await repo.record("wd-a", status="warn", transitioned=True, paged=False, now=T0)
                old = T0 - dt.timedelta(hours=30)
                await repo.record("wd-old", status="down", transitioned=True, paged=True, now=old)
                # a job from BEFORE the cooldown window is an older episode's, not this one's
                await _job(session, jobs, "look", "wd-a", T0 - dt.timedelta(seconds=601))
                await session.commit()
                got = await _ask(repo, jobs)
                assert [r["trigger_key"] for r in got] == ["wd-a"], "the lookback did not bound wd-old"
                await _job(session, jobs, "look", "wd-a", T0 - dt.timedelta(seconds=599))
                await session.commit()
                assert await _ask(repo, jobs) == []

    asyncio.run(main())


def test_subjects_are_owed_one_key_each_whatever_the_row_age() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema):
            state, jobs = await _tables(maker, schema)
            async with maker() as session:
                repo = WatchdogStateStore(session, state)
                old = T0 - dt.timedelta(hours=72)
                await repo.record("wd-s", status="down", transitioned=True, paged=True, now=old)
                await repo.record_subjects("wd-s", ["b", "a"])
                await _job(session, jobs, "look", "wd-s/a", old)
                await session.commit()
                got = await _ask(repo, jobs)
                assert [r["trigger_key"] for r in got] == ["wd-s/b"]
                assert got[0]["last_transition_at"] == old

    asyncio.run(main())


@pytest.mark.parametrize("now", [None, T0.replace(tzinfo=None)], ids=["none", "naive"])
def test_a_non_aware_anchor_is_refused_before_any_sql(now: object) -> None:
    repo = WatchdogStateStore(None, "s.t")
    with pytest.raises(TypeError, match="aware datetime"):
        asyncio.run(_ask(repo, "s.j", now))  # type: ignore[arg-type]


def test_the_job_table_name_is_validated() -> None:
    repo = WatchdogStateStore(None, "s.t")
    with pytest.raises(ValueError, match="job table"):
        asyncio.run(_ask(repo, "s.j; DROP TABLE x"))
