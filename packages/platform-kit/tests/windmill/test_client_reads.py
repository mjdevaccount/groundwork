"""The 0.9 reads of WindmillEngine beyond the shared suite: what the server files under a runnable
without running it is not a run, a variable is a string or blind, and every shape the server could
answer wrong lands in one named blind reason."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from platform_kit.jobs import EngineBlind, Run, Runnable
from platform_kit.testing.jobs import World, sample_world
from platform_kit.windmill.client import NOT_EXECUTIONS, WindmillEngine

from .fake_server import TOKEN, WS, FakeWindmill

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


def make(transport: object) -> WindmillEngine:
    return WindmillEngine(
        "http://wm.example.invalid:8000/",
        WS,
        token_source=lambda: TOKEN,
        transport=transport,  # type: ignore[arg-type]
        sleep=lambda _s: None,
        clock=lambda: T0,
    )


def answer(status: int, body: object) -> object:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return lambda url, headers, timeout_s: (status, raw)


def blind(call: object) -> str:
    with pytest.raises(EngineBlind) as info:
        call()  # type: ignore[operator]
    return info.value.reason


def run(n: int, runnable: str = "f/demo/a") -> Run:
    at = T0 + timedelta(minutes=n)
    return Run(f"x-{n}", "success", at, runnable=runnable, started_at=at, ended_at=at)


# -- runs: executions only --------------------------------------------------------------------------
def test_runs_leave_out_every_job_that_is_not_an_execution() -> None:
    server = FakeWindmill(
        sample_world(),
        extra_completed=[(run(10 + i), kind) for i, kind in enumerate(NOT_EXECUTIONS)] + [(run(30), "script")],
    )
    got = make(server).runs(since=T0, runnable="f/demo/a")
    assert [r.id for r in got] == ["x-30", "run-3", "run-1"]
    query = parse_qs(urlsplit(server.calls[-1]).query)
    assert query["job_kinds"] == [",".join(f"!{k}" for k in NOT_EXECUTIONS)]
    assert query["script_path_exact"] == ["f/demo/a"]


def test_without_the_kind_filter_the_fake_would_count_them() -> None:
    """The fake server honours `job_kinds`, so the test above can fail: drop the filter and the
    dependency job is counted."""
    server = FakeWindmill(World(runs=[run(1)]), extra_completed=[(run(2), "flowdependencies")])
    since = T0.isoformat().replace("+", "%2B")
    status, body = server(
        f"http://wm.example.invalid:8000/api/w/{WS}/jobs/completed/list?started_after={since}",
        {"Authorization": f"Bearer {TOKEN}"},
        1.0,
    )
    assert status == 200
    assert len(json.loads(body)) == 2


# -- schedule(path) ---------------------------------------------------------------------------------
def test_schedule_path_is_quoted_and_an_empty_path_is_refused() -> None:
    server = FakeWindmill(sample_world())
    assert make(server).schedule("f/demo/a").args == {"n": 1}
    assert server.calls == ["http://wm.example.invalid:8000/api/w/demo/schedules/get/f/demo/a"]
    with pytest.raises(ValueError, match="path"):
        make(server).schedule("")


def test_schedule_that_is_not_an_object_is_bad_response() -> None:
    assert blind(lambda: make(answer(200, [1])).schedule("f/x")) == "bad_response"


# -- runnables / runnable ---------------------------------------------------------------------------
def test_runnables_read_both_listings_once() -> None:
    server = FakeWindmill(sample_world())
    make(server).runnables()
    routes = [urlsplit(u).path.rsplit("/", 2)[-2] for u in server.calls]
    assert routes == ["flows", "scripts"]


def test_a_runnable_listed_twice_differently_is_bad_response() -> None:
    rows = [{"path": "f/a", "edited_at": "2026-01-01T00:00:00Z"}, {"path": "f/a", "edited_at": None}]
    assert blind(make(answer(200, rows)).runnables) == "bad_response"


def test_a_runnable_listed_twice_identically_is_one() -> None:
    rows = [{"path": "f/a", "edited_at": None, "created_at": None}] * 2
    assert make(answer(200, rows)).runnables() == [Runnable("f/a", True), Runnable("f/a", False)]


def test_an_archived_runnable_is_not_found() -> None:
    row = {"path": "f/a", "edited_at": None, "schema": None, "archived": True}
    assert blind(lambda: make(answer(200, row)).runnable("f/a", is_flow=True)) == "not_found"


@pytest.mark.parametrize(("auto_kind", "found"), [("lib", False), (None, True), ("future_kind", True)])
def test_a_library_script_is_not_found_and_any_other_kind_is(auto_kind: str | None, found: bool) -> None:
    """`scripts/get/p` answers a library (no main) that `scripts/list` leaves out; the list is a
    deny-list on `lib` alone, so an unknown kind stays a runnable."""
    row = {"path": "f/a", "created_at": None, "schema": None, "auto_kind": auto_kind}
    read = lambda: make(answer(200, row)).runnable("f/a", is_flow=False)  # noqa: E731
    assert (read().path == "f/a") if found else (blind(read) == "not_found")


def test_a_script_is_read_from_its_own_route() -> None:
    server = FakeWindmill(sample_world())
    got = make(server).runnable("f/demo/a", is_flow=False)
    assert got.inputs == {"x": {"type": "string"}}
    assert server.calls == ["http://wm.example.invalid:8000/api/w/demo/scripts/get/p/f/demo/a"]
    with pytest.raises(ValueError, match="path"):
        make(server).runnable("", is_flow=True)


@pytest.mark.parametrize(
    "schema",
    [[1], {"properties": [1]}, {"properties": {"a": 1}}],
    ids=["not-an-object", "properties-not-an-object", "a-property-not-an-object"],
)
def test_a_malformed_schema_is_bad_response(schema: object) -> None:
    row = {"path": "f/a", "edited_at": None, "schema": schema}
    assert blind(lambda: make(answer(200, row)).runnable("f/a", is_flow=True)) == "bad_response"


def test_a_schema_without_properties_declares_none() -> None:
    row = {"path": "f/a", "edited_at": None, "schema": {"type": "object"}}
    assert make(answer(200, row)).runnable("f/a", is_flow=True).inputs == {}


def test_inputs_are_read_only() -> None:
    got = make(FakeWindmill(sample_world())).runnable("f/demo/a", is_flow=True)
    assert got.inputs is not None
    with pytest.raises(TypeError):
        got.inputs["n"]["type"] = "string"  # type: ignore[index]


# -- variable (adapter only) ------------------------------------------------------------------------
def test_variable_reads_a_string_and_names_the_path_not_the_value() -> None:
    server = FakeWindmill(World(), variables={"u/admin/k": "s3cret", "u/admin/n": 7})
    engine = make(server)
    assert engine.variable("u/admin/k") == "s3cret"
    assert server.calls == ["http://wm.example.invalid:8000/api/w/demo/variables/get_value/u/admin/k"]
    with pytest.raises(EngineBlind) as info:
        engine.variable("u/admin/n")
    assert info.value.reason == "bad_response"
    assert "u/admin/n" in str(info.value)
    assert blind(lambda: engine.variable("u/admin/missing")) == "not_found"
    with pytest.raises(ValueError, match="path"):
        engine.variable("")
