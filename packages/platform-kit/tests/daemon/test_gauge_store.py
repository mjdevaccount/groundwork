"""daemon.gauge_store: one statement template per statement, two bind styles; a counter row is ADDED to.

The statements' effect on a real Postgres is `test_gauge_store_pg.py`; here, what each store hands
its executor. Every refusal has an accepting twin.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

import pytest

from platform_kit.daemon.gauge_store import AsyncGaugeStore, GaugeStore, ddl, row_params, statements
from platform_kit.daemon.gauges import Gauge, Total

T0 = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.UTC)
TABLE = "tel.gauges"


class Recorder:
    """A sync executor that records (sql, params) and answers from a queue of row lists."""

    def __init__(self, *answers: list[dict[str, Any]]) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.answers = list(answers)

    def __call__(self, sql: str, params: Any, /) -> list[dict[str, Any]]:
        self.calls.append((sql, dict(params)))
        return self.answers.pop(0) if self.answers else []


class AsyncRecorder(Recorder):
    async def run(self, sql: str, params: Any, /) -> list[dict[str, Any]]:
        return self(sql, params)


def _binds(sql: str, style: str) -> set[str]:
    return set(re.findall(r"(?<!:):([a-z_]+)" if style == "named" else r"%\(([a-z_]+)\)s", sql))


@pytest.mark.parametrize("style", ["named", "pyformat"])
def test_both_bind_styles_render_the_same_statements(style: Any) -> None:
    a, b = statements(TABLE, style), statements(TABLE, "pyformat" if style == "named" else "named")
    for field in ("upsert", "add", "retire", "prune", "read_all", "local_timeouts"):
        sa, sb = getattr(a, field), getattr(b, field)
        assert _binds(sa, style) == _binds(sb, "pyformat" if style == "named" else "named"), field
        assert (TABLE in sa or field == "local_timeouts") and "{" not in sa, field


def test_the_counter_form_adds_and_a_null_keeps_the_other_side() -> None:
    s = statements(TABLE)
    assert f"COALESCE({TABLE}.value + EXCLUDED.value, EXCLUDED.value, {TABLE}.value)" in s.add
    assert "value = EXCLUDED.value" in s.upsert and "COALESCE" not in s.upsert
    assert "set_config('statement_timeout', :ms, true)" in s.local_timeouts
    assert "set_config('lock_timeout', :ms, true)" in s.local_timeouts, "is_local=true, or the SET leaks"
    assert "labels::text" in s.read_all, "a :: cast is not a bind"


@pytest.mark.parametrize("bad", ["gauges", "Tel.gauges", "tel.gauges; drop", "tel.g-x"])
def test_the_table_is_validated_because_it_is_interpolated(bad: str) -> None:
    with pytest.raises(ValueError, match="gauge table"):
        statements(bad)
    with pytest.raises(ValueError, match="gauge table"):
        ddl(bad)
    assert "CREATE TABLE IF NOT EXISTS tel.gauges" in ddl(TABLE)
    assert "DEFAULT '{}'::jsonb" in ddl(TABLE)


def test_an_unknown_paramstyle_is_refused() -> None:
    with pytest.raises(ValueError, match="paramstyle"):
        statements(TABLE, "qmark")  # type: ignore[arg-type]


def test_row_params_write_null_as_null_sort_labels_and_refuse_what_cannot_render() -> None:
    p = row_params("worker", Gauge("svc_x", None, {"b": "2", "a": "1"}), T0)
    assert p == {"daemon": "worker", "name": "svc_x", "labels": '{"a": "1", "b": "2"}', "value": None,
                 "observed_at": T0}  # fmt: skip
    assert row_params("worker", Gauge("svc_x", 3), T0)["value"] == 3.0
    with pytest.raises(ValueError, match="bad metric row"):
        row_params("bad-daemon", Gauge("svc_x", 1.0), T0)
    with pytest.raises(ValueError, match="bad labels"):
        row_params("worker", Gauge("svc_x", 1.0, {"daemon": "forged"}), T0)


def test_the_sync_store_sets_gauges_adds_counters_and_refuses_before_writing_anything() -> None:
    x = Recorder()
    store = GaugeStore(x, TABLE)
    store.set_local_timeouts(2.0)
    assert store.upsert("worker", [Gauge("svc_tick_ts", 1.0), Total("svc_events_total", 3.0)], T0) == 2
    (t_sql, t_p), (g_sql, g_p), (c_sql, c_p) = x.calls
    assert t_sql == store.sql.local_timeouts and t_p == {"ms": "2000"}
    assert g_sql == store.sql.upsert and "%(daemon)s" in g_sql and g_p["observed_at"] == T0
    assert c_sql == store.sql.add and c_p["value"] == 3.0
    x.calls.clear()
    with pytest.raises(ValueError, match="bad metric row"):
        store.upsert("worker", [Gauge("svc_ok", 1.0), Gauge("svc bad", 1.0)])
    assert x.calls == [], "one unrenderable row: nothing runs (the caller splits first)"


def test_the_sync_store_reads_retires_and_prunes() -> None:
    gone = {"daemon": "worker", "name": "svc_x", "labels": {}, "observed_at": T0}
    x = Recorder([gone], [], [gone, gone])
    store = GaugeStore(x, TABLE)
    assert store.retire("worker", [Gauge("svc_x", 9.0), Gauge("svc_y", None, {"r": "a"})]) == [gone]
    assert x.calls[1][1] == {"daemon": "worker", "name": "svc_y", "labels": '{"r": "a"}'}, "value never read"
    assert store.prune_older_than(60.0, now=T0) == [gone, gone]
    assert x.calls[-1] == (store.sql.prune, {"cutoff": T0 - dt.timedelta(seconds=60)})


def test_the_unrenderable_prune_deletes_only_what_the_render_would_count() -> None:
    rows = [
        {"daemon": "worker", "name": "svc_ok", "labels": {}, "value": 1.0, "observed_at": T0},
        {"daemon": "bad-daemon", "name": "svc_ok", "labels": "{}", "value": 1.0, "observed_at": T0},
        {"daemon": "worker", "name": "svc_x", "labels": json.dumps({"b k": "1"}), "value": 1.0, "observed_at": T0},
    ]
    x = Recorder(rows, [{"gone": 1}], [{"gone": 2}])
    assert GaugeStore(x, TABLE).prune_unrenderable() == [{"gone": 1}, {"gone": 2}]
    assert [p for _, p in x.calls[1:]] == [
        {"daemon": "bad-daemon", "name": "svc_ok", "labels": "{}"},
        {"daemon": "worker", "name": "svc_x", "labels": '{"b k": "1"}'},
    ]


async def test_the_async_store_runs_the_same_statements_in_named_binds() -> None:
    gone = {"daemon": "worker", "name": "svc_x", "labels": {}, "observed_at": T0}
    rows = [{"daemon": "bad-daemon", "name": "svc_ok", "labels": {}, "value": 1.0, "observed_at": T0}]
    x = AsyncRecorder([gone])
    store = AsyncGaugeStore(x.run, TABLE)
    assert await store.retire("worker", [Gauge("svc_x", None)]) == [gone]
    assert await store.upsert("worker", [Total("svc_events_total", 1.0)]) == 1
    assert x.calls[-1][0] == store.sql.add and ":daemon" in store.sql.add
    assert isinstance(x.calls[-1][1]["observed_at"], dt.datetime)
    x.answers = [rows, rows, [gone], [gone]]
    assert await store.read_all() == rows
    assert await store.prune_unrenderable() == [gone]
    assert await store.prune_older_than(1.0) == [gone]
