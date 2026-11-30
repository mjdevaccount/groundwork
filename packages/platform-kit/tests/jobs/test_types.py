"""The port's value types refuse what the rules forbid: naive datetimes, unknown states, empty ids."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from platform_kit.jobs import EngineBlind, LiveSchedule, Run, Runnable, ScheduleSpec

T = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
NAIVE = datetime(2026, 1, 5, 12, 0)  # noqa: DTZ001 - the refused case


def spec(**kw: object) -> ScheduleSpec:
    base: dict[str, object] = {
        "path": "f/x/a",
        "runnable": "f/x/a",
        "is_flow": True,
        "cron": "0 0 * * * *",
        "timezone": "UTC",
        "enabled": True,
    }
    return ScheduleSpec(**{**base, **kw})  # type: ignore[arg-type]


def test_a_spec_needs_a_path_and_a_runnable() -> None:
    with pytest.raises(ValueError, match="path and a runnable"):
        spec(path="")
    with pytest.raises(ValueError, match="path and a runnable"):
        spec(runnable="")


def test_args_are_copied_into_a_read_only_view_and_unknown_stays_none() -> None:
    src = {"n": 1}
    s = spec(args=src)
    src["n"] = 2
    assert s.args == {"n": 1}
    with pytest.raises(TypeError):
        s.args["n"] = 3  # type: ignore[index]
    assert spec().args is None


def test_a_live_schedule_refuses_naive_times_and_exposes_its_path() -> None:
    assert LiveSchedule(spec(), next_at=T).path == "f/x/a"
    with pytest.raises(ValueError, match="next_at must carry a timezone"):
        LiveSchedule(spec(), next_at=NAIVE)
    with pytest.raises(ValueError, match="paused_until must carry a timezone"):
        LiveSchedule(spec(), paused_until=NAIVE)


def test_a_run_refuses_an_unknown_state_and_naive_times() -> None:
    assert Run("r", "success", T).runnable is None
    with pytest.raises(ValueError, match="run state 'done'"):
        Run("r", "done", T)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="created_at"):
        Run("r", "success", NAIVE)
    with pytest.raises(ValueError, match="ended_at"):
        Run("r", "success", T, ended_at=NAIVE)


def test_engine_blind_carries_reason_status_and_detail() -> None:
    assert str(EngineBlind("auth")) == "auth"
    assert str(EngineBlind("auth", status=401)) == "auth 401"
    assert str(EngineBlind("http", "boom", status=500)) == "http 500: boom"
    e = EngineBlind("unreachable", "down")
    assert (e.reason, e.status, e.detail, str(e)) == ("unreachable", None, "down", "unreachable: down")
    with pytest.raises(ValueError, match="blind reason 'nope'"):
        EngineBlind("nope")  # type: ignore[arg-type]


def test_a_runnable_needs_a_path_and_an_aware_edit_time() -> None:
    with pytest.raises(ValueError, match="path"):
        Runnable("", True)
    with pytest.raises(ValueError, match="edited_at"):
        Runnable("f/x/a", True, NAIVE)


def test_a_runnables_inputs_are_a_read_only_copy() -> None:
    src = {"n": {"type": "integer"}}
    r = Runnable("f/x/a", True, T, src)
    src["n"]["type"] = "string"
    assert r.inputs == {"n": {"type": "integer"}}
    with pytest.raises(TypeError):
        r.inputs["m"] = {}  # type: ignore[index]
    assert Runnable("f/x/a", False).inputs is None
