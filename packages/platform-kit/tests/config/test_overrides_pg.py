"""platform_kit.config.overrides.store against a REAL Postgres, over tables the test names.

The ledger's audit trigger, its CHECK and its append-only guard come from `ledger_ddl`, so every
store statement runs against the shape it reads: an attributed write lands with its actor, an
unattributed one is named, a disabled trigger makes the ledger diverge, a stamped row resolves and a
forgotten stamp is found."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from platform_kit.config.overrides import LedgerSpec, OverrideActor, judge, judge_unstamped, trigger_faults
from platform_kit.config.overrides.store import (
    ConfigVersionStore,
    FlagStore,
    OverrideLedgerStore,
    flags_ddl,
    ledger_ddl,
    versions_ddl,
)

from ..pg import scratch_schema

ACTOR = OverrideActor("human:op@example.invalid", "PATCH /flags/work")


def _spec(schema: str) -> LedgerSpec:
    return LedgerSpec(
        ledger=f"{schema}.overrides",
        tables={f"{schema}.flags": (("flag",), ("enabled",)),
                f"{schema}.actions": (("feature", "action"), ("enabled", "lane"))},
        set_by_setting="app.set_by",
        reason_setting="app.reason",
        baseline_actor="baseline",
    )  # fmt: skip


async def _setup(session: Any, schema: str) -> LedgerSpec:
    spec = _spec(schema)
    stmts = [
        *flags_ddl(f"{schema}.flags"),
        f"CREATE TABLE {schema}.actions (feature text, action text, enabled boolean, lane int, handler text, t int, "
        "PRIMARY KEY (feature, action))",
        *ledger_ddl(spec),
    ]
    for stmt in stmts:
        await session.execute(text(stmt))
    await session.commit()
    return spec


def test_the_ledger_records_attributes_and_audits_both_ways() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema), maker() as s:
            spec = await _setup(s, schema)
            ledger = OverrideLedgerStore(s, spec)
            assert trigger_faults(spec, await ledger.triggers()) == []
            assert await ledger.diverged() == [] and await ledger.active() == []

            # attributed: the actor lands on every row the trigger writes in this transaction
            await ledger.attribute(ACTOR)
            await FlagStore(s, f"{schema}.flags").set("work", True, note="n")
            await s.execute(text(f"INSERT INTO {schema}.actions VALUES ('f', 'a', true, 1, 'x.y', 7)"))
            await s.commit()
            active = {(r["domain"], r["knob"]): r for r in await ledger.active()}
            assert set(active) == {(f"{schema}.flags", "work.enabled"), (f"{schema}.actions", "f.a.enabled"),
                                   (f"{schema}.actions", "f.a.lane")}  # fmt: skip
            assert {k: (type(r["value"]), r["value"], r["set_by"], r["reason"]) for (_d, k), r in active.items()} == {
                "work.enabled": (bool, True, ACTOR.set_by, ACTOR.reason),
                "f.a.enabled": (bool, True, ACTOR.set_by, ACTOR.reason),
                "f.a.lane": (int, 1, ACTOR.set_by, ACTOR.reason)}  # fmt: skip
            assert await ledger.diverged() == []
            assert judge(spec, await ledger.triggers(), [], []).status.value == "ok"

            # the actor lapsed at commit: the next write is unattributed, and named
            await s.execute(text(f"UPDATE {schema}.actions SET handler = 'z' WHERE feature = 'f'"))  # not operational
            n0 = len(await ledger.recent(hours=1))
            await s.execute(text(f"UPDATE {schema}.actions SET lane = 2 WHERE feature = 'f'"))
            await s.commit()
            recent = await ledger.recent(hours=1)
            assert len(recent) == n0 + 1 and recent[0]["knob"] == "f.a.lane" and recent[0]["value"] == 2
            un = await ledger.unattributed(hours=1)
            assert [u["knob"] for u in un] == ["f.a.lane"] and un[0]["set_by"].startswith("sql:")
            assert un[0]["reason"] == "unattributed update"
            assert judge(spec, await ledger.triggers(), [], un).status.value == "warn"

            # between: every change in the window, oldest first; a baseline row is not a change
            await s.execute(text(f"INSERT INTO {schema}.overrides (domain, knob, value, set_by, reason) "
                                 f"VALUES ('{schema}.flags', 'old.enabled', 'true', 'baseline', 'seed')"))  # fmt: skip
            await s.commit()
            now = dt.datetime.now(dt.UTC)
            got = await ledger.between(since=now - dt.timedelta(hours=1), until=now + dt.timedelta(minutes=1))
            assert [r["knob"] for r in got][-1] == "f.a.lane" and "old.enabled" not in {r["knob"] for r in got}

            # a deleted row: SQL NULL newest value, so the ledger still holds
            await s.execute(text(f"DELETE FROM {schema}.flags WHERE flag = 'work'"))
            await s.commit()
            assert await ledger.diverged() == [{"domain": f"{schema}.flags", "knob": "old.enabled",
                                                "live": None, "ledger": True}]  # fmt: skip

    asyncio.run(main())


def test_a_disabled_trigger_diverges_and_the_ledger_refuses_what_it_must() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema), maker() as s:
            spec = await _setup(s, schema)
            ledger = OverrideLedgerStore(s, spec)
            await s.execute(text(f"ALTER TABLE {schema}.flags DISABLE TRIGGER config_override_audit"))
            await FlagStore(s, f"{schema}.flags").set("dark", True)
            diverged, triggers = await ledger.diverged(), await ledger.triggers()
            assert diverged == [{"domain": f"{schema}.flags", "knob": "dark.enabled", "live": True, "ledger": None}]
            assert f"{schema}.flags: config_override_audit trigger is DISABLED" in trigger_faults(spec, triggers)
            assert judge(spec, triggers, diverged, []).status.value == "down"
            await s.rollback()

            ins = (f"INSERT INTO {schema}.overrides (domain, knob, value, set_by, reason) "
                   f"VALUES ('{schema}.actions', :k, 'true', 't', 't')")  # fmt: skip
            await s.execute(text(ins), {"k": "f.a.enabled"})  # operational: lands
            with pytest.raises(DBAPIError, match="operational_only"):
                async with s.begin_nested():
                    await s.execute(text(ins), {"k": "f.a.handler"})  # not operational: refused
            with pytest.raises(DBAPIError, match="append-only"):
                async with s.begin_nested():
                    await s.execute(text(f"UPDATE {schema}.overrides SET reason = 'x'"))
            await s.rollback()

            # the baseline is not a change; a spec with no baseline lists every row
            seed = (f"INSERT INTO {schema}.overrides (domain, knob, value, set_by, reason) "
                    f"VALUES ('{schema}.flags', :k, 'true', :b, 'r')")  # fmt: skip
            await s.execute(text(seed), {"k": "seeded.enabled", "b": "baseline"})
            await s.execute(text(seed), {"k": "moved.enabled", "b": "human:x"})
            await s.commit()
            now = dt.datetime.now(dt.UTC)
            window = {"since": now - dt.timedelta(hours=1), "until": now + dt.timedelta(minutes=1)}
            assert [r["knob"] for r in await ledger.between(**window)] == ["moved.enabled"]
            bare = OverrideLedgerStore(s, dataclasses.replace(spec, baseline_actor=None))
            assert [r["knob"] for r in await bare.between(**window)] == ["seeded.enabled", "moved.enabled"]

    asyncio.run(main())


def test_a_stamp_resolves_and_a_forgotten_one_is_found() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema), maker() as s:
            graded = f"{schema}.decisions"
            for stmt in [*versions_ddl(f"{schema}.versions"),
                         f"CREATE TABLE {graded} (ts timestamptz NOT NULL DEFAULT now(), config_fp text)"]:  # fmt: skip
                await s.execute(text(stmt))
            store = ConfigVersionStore(s, f"{schema}.versions", {graded: "ts"})
            assert await store.audit(graded, hours=1) == {
                "stamp_since": None, "rows": 0, "unstamped_after": 0, "unresolved": 0, "fingerprints": 0,
                "unstamped_recent": 0}  # fmt: skip
            await s.execute(text(f"INSERT INTO {graded} (config_fp) VALUES (NULL)"))  # before the stamp shipped
            assert (await store.audit(graded, hours=1))["unstamped_recent"] == 1
            await s.commit()

            await store.record(fp="f1", set_name=graded, values={"d": {"k": 1}}, git_sha=None)
            await store.record(fp="f1", set_name=graded, values={"d": {"k": 2}}, git_sha="x")  # idempotent
            assert await store.resolve("f1", graded) == {"d": {"k": 1}}
            assert await store.resolve("f1", "other.table") is None
            await s.execute(text(f"INSERT INTO {graded} (config_fp) VALUES ('f1'), (NULL), ('ffff')"))
            a = await store.audit(graded, hours=1)
            assert (a["rows"], a["unstamped_after"], a["unresolved"], a["fingerprints"]) == (4, 1, 1, 2)
            assert a["stamp_since"] is not None
            assert judge_unstamped({graded: a}, versions_table=f"{schema}.versions").status.value == "down"
            with pytest.raises(KeyError, match="not a stamped graded table"):
                await store.audit(f"{schema}.other", hours=1)
            await s.rollback()

    asyncio.run(main())


def test_the_flag_store_round_trips() -> None:
    async def main() -> None:
        async with scratch_schema() as (maker, schema), maker() as s:
            for stmt in flags_ddl(f"{schema}.flags"):
                await s.execute(text(stmt))
            flags = FlagStore(s, f"{schema}.flags")
            assert await flags.enabled("x") is True and await flags.enabled("x", default=False) is False
            assert await flags.row("x") is None and await flags.all() == []
            await flags.set("x", False, note="why")
            await flags.set("x", True)  # keeps the note
            row = await flags.row("x")
            assert row is not None and (row["enabled"], row["note"]) == (True, "why")
            assert await flags.enabled("x", default=False) is True
            listed = await flags.all()
            assert [r["flag"] for r in listed] == ["x"] and isinstance(listed[0]["updated_at"], str)
            await s.rollback()

    asyncio.run(main())


def test_every_store_refuses_a_name_it_would_interpolate() -> None:
    for build in (
        lambda: FlagStore(None, "flags"),
        lambda: ConfigVersionStore(None, "a.versions", {"a.t": "ts; drop"}),
        lambda: ConfigVersionStore(None, "a.versions", {"t": "ts"}),
        lambda: ConfigVersionStore(None, "a.versions", {"a.t": "ts"}, fp_column="Fp"),
        lambda: versions_ddl("versions"),
        lambda: flags_ddl("A.flags"),
    ):
        with pytest.raises(ValueError, match=r"must be"):
            build()
