"""AuthStore and KeyUsageStore against a REAL Postgres, over tables whose names the test chooses.

WHY: the denial upsert once matched neither partial unique index and had never succeeded; only a
real database proves an ON CONFLICT clause infers the index it names."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from sqlalchemy import text

from platform_kit.service.auth.authenticators import KeyUsage
from platform_kit.service.auth.key_usage import KeyUsageStore, flush_once
from platform_kit.service.auth.key_usage import ddl as key_ddl
from platform_kit.service.auth.store import AuthStore, ddl
from platform_kit.service.auth.users import set_role

from ..pg import scratch_schema


def _row(**kw: Any) -> dict[str, Any]:
    base = {"path": "/x", "method": "POST", "permission": "write", "principal_kind": "anonymous",
            "principal_id": None, "client_ip": "192.0.2.1", "user_agent": "Mozilla/5.0", "n": 1}  # fmt: skip
    return {**base, **kw}


async def _store(maker: Any, schema: str) -> tuple[Any, dict[str, str]]:
    names = {"denials": f"{schema}.denials", "roles": f"{schema}.roles", "observation": f"{schema}.obs"}
    async with maker() as s:
        for stmt in ddl(**names):
            await s.execute(text(stmt))
        await s.execute(text(key_ddl(f"{schema}.keys")))
        await s.commit()
    return maker, names


async def test_denials_upsert_on_both_partial_indexes_and_summarize_in_the_window() -> None:
    async with scratch_schema() as (maker, schema):
        _, names = await _store(maker, schema)
        async with maker() as s:
            st = AuthStore(s, **names)
            await st.flush_denials([], config_hash="h")  # nothing to say is a no-op
            rows = [_row(), _row(principal_kind="human", principal_id="a@example.test", n=2)]
            await st.flush_denials(rows, config_hash="h")
            await st.flush_denials(
                [_row(n=5), _row(principal_kind="human", principal_id="a@example.test", n=1)], config_hash="h"
            )
            await s.commit()
            summary = await st.denial_summary(config_hash="h", window_seconds=3600)
            assert (summary["total"], summary["distinct_kinds"], summary["all_time"]) == (7, 2, 7)
            assert (await st.denial_summary(config_hash="other", window_seconds=0))["total"] == 0

            top = await st.top_denials(config_hash="h", window_seconds=3600)
            assert [r["count"] for r in top] == [5, 2] and all(r["in_window"] for r in top)
            assert top[0]["what"] == "POST /x | needs=write | had=anonymous: | from=192.0.2.1 | ua=Mozilla/5.0"

            refused = await st.browser_refusals(path="/x", window_seconds=3600)
            assert refused["callers"] == 2 and refused["newest"].endswith("from 192.0.2.1")
            assert (await st.browser_refusals(path="/nope", window_seconds=3600))["callers"] == 0


async def test_last_seen_advances_only_when_n_grew() -> None:
    async with scratch_schema() as (maker, schema):
        _, names = await _store(maker, schema)
        async with maker() as s:
            st = AuthStore(s, **names)
            await st.flush_denials([_row(n=3)], config_hash="h")
            await s.execute(text(f"UPDATE {names['denials']} SET last_seen = now() - interval '1 day'"))
            await st.flush_denials([_row(n=3)], config_hash="h")  # the same running total, re-flushed
            assert (await st.denial_summary(config_hash="h", window_seconds=3600))["total"] == 0
            await st.flush_denials([_row(n=4)], config_hash="h")
            assert (await st.denial_summary(config_hash="h", window_seconds=3600))["total"] == 4


async def test_the_role_table_satisfies_the_user_store_and_its_guard() -> None:
    async with scratch_schema() as (maker, schema):
        _, names = await _store(maker, schema)
        async with maker() as s:
            st = AuthStore(s, **names)
            await st.upsert_user(email=" Boss@Example.test", role="owner", note="n", granted_by=None)
            await st.upsert_user(email="op@example.test", role="operator", note=None, granted_by="boss@example.test")
            assert await st.role_map() == {"boss@example.test": "owner", "op@example.test": "operator"}
            assert await st.count_owners() == 1
            from platform_kit.service.auth.users import GuardViolation

            with pytest.raises(GuardViolation):
                await set_role(st, email="boss@example.test", role="viewer", actor=None)
            await st.delete_user("OP@example.test")
            assert [u["email"] for u in await st.list_users()] == ["boss@example.test"]


async def test_the_observation_window_accumulates_and_resets_on_a_new_rule_set() -> None:
    async with scratch_schema() as (maker, schema):
        _, names = await _store(maker, schema)
        async with maker() as s:
            st = AuthStore(s, **names)
            a = await st.bump_observation(
                checks_delta=3, attributed_delta=1, config_hash="h1", machine_write_paths=["/w"]
            )
            b = await st.bump_observation(
                checks_delta=2, attributed_delta=-5, config_hash="h1", machine_write_paths=["/v", "/w"]
            )
            assert (b["checks_total"], b["attributed_total"], sorted(b["machine_write_paths"])) == (5, 1, ["/v", "/w"])
            assert b["window_started_at"] == a["window_started_at"]
            c = await st.bump_observation(checks_delta=1, attributed_delta=0, config_hash="h2")
            assert (c["checks_total"], c["machine_write_paths"], c["config_hash"]) == (1, [], "h2")


async def test_key_usage_folds_and_never_moves_last_seen_backwards() -> None:
    async with scratch_schema() as (maker, schema):
        await _store(maker, schema)
        table = f"{schema}.keys"
        usage = KeyUsage()
        assert await flush_once(usage, maker, table) == 0  # nothing seen: no session opened

        usage.note("fp-a")
        usage.note("fp-a")
        assert await flush_once(usage, maker, table) == 1
        async with maker() as s:
            st = KeyUsageStore(s, table)
            old = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
            assert await st.merge({}, {}) == 0
            await st.merge({"fp-a": old}, {"fp-a": 1})  # a stale view written second
            await s.commit()
            (row,) = await st.all()
        assert row["fingerprint"] == "fp-a" and row["hits"] == 3 and row["last_seen_at"] > old
        assert row["idle_seconds"] >= 0
