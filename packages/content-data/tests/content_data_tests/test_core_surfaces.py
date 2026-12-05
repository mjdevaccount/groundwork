"""The small core surfaces a host binds: the ports binding, the testing kit, embed vectors, the
rendered `content.yaml` schema and the session-bound SQL base. Each is proven both ways: the
working path, and the refusal it exists to make."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest
from llm_ports.ports import Embedded
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from content_data import ports
from content_data.rag.vectors import EmbedError, vectors
from content_data.registry import plugins, schema
from content_data.repositories.base import SqlRepository
from content_data.testing import FakeRuns, unbound
from content_data_tests.synthetic import domain


@dataclass(frozen=True, slots=True)
class _Ports(ports.Ports):
    pass


def test_ports_bind_once_and_refuse_a_second_root() -> None:
    first = ports.Ports(runs=FakeRuns())
    was_bound = ports.is_bound()
    with unbound():
        assert not ports.is_bound()
        with pytest.raises(ports.PortsUnbound, match=r"content_data\.ports\.bind\(\)"):
            ports.ports()
        ports.bind(first)
        ports.bind(first)  # the same object again is a no-op
        assert ports.ports() is first and ports.is_bound()
        with pytest.raises(ports.PortsAlreadyBound):
            ports.bind(_Ports(runs=FakeRuns()))
    assert ports.is_bound() == was_bound  # unbound() restored the previous binding


async def test_fake_runs_answers_like_a_ledger() -> None:
    runs = FakeRuns()
    assert isinstance(runs, ports.RunLedger)
    await runs.append(None, kind="eval", params={"embed_model": "a"}, metrics={"verdict": "pass"})
    await runs.append(None, kind="eval", params={"embed_model": "b"}, metrics={"verdict": "fail"})
    last = await runs.append(None, kind="other", params={}, metrics={}, notes="n")
    assert last["id"] == 3 and last["notes"] == "n"
    assert [r["id"] for r in await runs.recent(None, kind="eval")] == [2, 1]
    assert [r["id"] for r in await runs.recent(None, kind="eval", limit=1)] == [2]
    hit = await runs.latest_with_verdict(None, kind="eval", verdicts=["pass"])
    assert hit is not None and hit["id"] == 1
    assert await runs.latest_with_verdict(None, kind="eval", verdicts=["pass"], embed_model="b") is None


def test_vectors_of_an_ok_result_and_a_refused_one() -> None:
    ok = Embedded(vectors=((0.5, 1.0),), outcome="ok", stamp="s@2")
    assert vectors(ok) == [[0.5, 1.0]]
    down = Embedded(vectors=(), outcome="unavailable", stamp="s@2", reason="wire down")
    with pytest.raises(EmbedError, match="unavailable: wire down"):
        vectors(down)


def test_the_rendered_schema_is_the_models_and_names_the_domains_kind() -> None:
    found = plugins.discover(builtins=domain.BUILTINS)
    text = schema.render(found, domain.HouseSource)
    body = json.loads(text)
    assert text.endswith("\n")
    assert body["$schema"] == schema.DIALECT
    assert "Source_meter" in json.dumps(body)
    assert schema.schema(found, domain.HouseSource) == body


async def test_sql_repository_runs_its_four_shapes() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.connect() as conn, AsyncSession(bind=conn) as session:
            repo = SqlRepository(session)
            await repo._exec("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
            await repo._exec("INSERT INTO t (id, name) VALUES (:i, :n)", i=1, n="a")
            await repo._exec("INSERT INTO t (id, name) VALUES (:i, :n)", i=2, n="b")
            assert await repo._rows("SELECT id, name FROM t ORDER BY id") == [
                {"id": 1, "name": "a"},
                {"id": 2, "name": "b"},
            ]
            assert await repo._first("SELECT name FROM t WHERE id = :i", i=2) == {"name": "b"}
            assert await repo._first("SELECT name FROM t WHERE id = :i", i=9) is None
            assert await repo._scalar("SELECT count(*) FROM t") == 2
    finally:
        await engine.dispose()


async def test_sql_repository_rows_hold_the_loop_for_at_most_inline_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """A long result is converted off the event loop; a short one never pays the thread hop.

    5.3M rows built into dicts ON the loop held a web service for 19.5s: the head of a result is
    converted inline, the rest in a worker thread, and every row comes back once, in order.
    """
    import threading

    from content_data.repositories import base

    seen: list[tuple[bool, int]] = []  # (on the loop's thread, rows converted)
    real = base._dicts

    def rec(rows: Any) -> list[dict[str, Any]]:
        out = real(rows)
        seen.append((threading.current_thread() is threading.main_thread(), len(out)))
        return out

    monkeypatch.setattr(base, "_dicts", rec)
    long_n = base.INLINE_ROWS + 501
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.connect() as conn, AsyncSession(bind=conn) as session:
            repo = SqlRepository(session)
            await repo._exec("CREATE TABLE t (id INTEGER PRIMARY KEY)")
            await repo._exec(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < :m) "
                "INSERT INTO t SELECT i FROM n",
                m=long_n,
            )
            rows = await repo._rows("SELECT id FROM t ORDER BY id")
            assert [r["id"] for r in rows] == list(range(1, long_n + 1))
            assert seen == [(True, base.INLINE_ROWS), (False, 501)]  # the tail ran on a worker thread
            seen.clear()
            short = await repo._rows("SELECT id FROM t WHERE id < :n ORDER BY id", n=base.INLINE_ROWS)
            assert len(short) == base.INLINE_ROWS - 1
            assert seen == [(True, base.INLINE_ROWS - 1)]  # under the bound: no thread hop
    finally:
        await engine.dispose()


async def test_rows_as_dicts_needs_only_iteration() -> None:
    """Iteration is the whole contract: a result that only iterates (a host's test double) converts too."""
    from content_data.repositories import base

    class Row:
        def __init__(self, i: int) -> None:
            self._mapping = {"i": i}

    class OnlyIterates:
        def __init__(self, n: int) -> None:
            self.n = n

        def __iter__(self) -> Any:
            return (Row(i) for i in range(self.n))

    n = base.INLINE_ROWS + 3
    assert [r["i"] for r in await base.rows_as_dicts(OnlyIterates(n))] == list(range(n))
    assert await base.rows_as_dicts(OnlyIterates(0)) == []
