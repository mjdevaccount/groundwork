"""BuildClock: an on-demand build's cost, outcome and in-flight clock as exposition lines. Absent
until something happened; a hung build shows only in `inflight_seconds`; the clock is owned."""

from __future__ import annotations

import pytest

from platform_kit.daemon.build_clock import BuildClock

EXTRAS = {"slowest_read_seconds": "The slowest single read of the last build."}


def _clock() -> BuildClock:
    return BuildClock("app_map_build", what="map build", phases=("total", "read"), extras=EXTRAS)


def _series(lines: list[str]) -> dict[str, float]:
    return {ln.rsplit(" ", 1)[0]: float(ln.rsplit(" ", 1)[1]) for ln in lines if not ln.startswith("#")}


def test_nothing_is_published_before_a_build_starts() -> None:
    assert _clock().render_lines() == []


def test_must_fire_a_hung_build_shows_in_flight_and_only_there() -> None:
    c = _clock()
    with c.running():
        got = _series(c.render_lines())
        assert set(got) == {"app_map_build_inflight_seconds"}, "a build in flight published an outcome"
        assert got["app_map_build_inflight_seconds"] >= 0.0
    assert c.render_lines() == [], "leaving the block did not remove the build's entry"


def test_a_finished_build_publishes_cost_outcome_and_state() -> None:
    c = _clock()
    with c.running():
        c.record({"total": 2.5, "read": 2.0}, slowest_read_seconds=0.75)
    got = _series(c.render_lines())
    assert got["app_map_build_inflight_seconds"] == 0.0
    assert got["app_map_build_last_attempt_failed"] == 0.0
    assert got['app_map_build_seconds{phase="total"}'] == 2.5
    assert got['app_map_build_seconds{phase="read"}'] == 2.0
    assert got["app_map_build_slowest_read_seconds"] == 0.75
    assert got['app_map_builds_total{outcome="ok"}'] == 1.0
    assert got['app_map_builds_total{outcome="failed"}'] == 0.0
    assert got["app_map_build_last_timestamp_seconds"] > 0
    lines = c.render_lines()
    assert "# TYPE app_map_builds_total counter" in lines
    assert lines.index("# TYPE app_map_build_slowest_read_seconds gauge") < lines.index(
        "# TYPE app_map_build_last_timestamp_seconds gauge"
    )


def test_a_failure_holds_until_a_real_success_and_keeps_the_last_cost() -> None:
    c = _clock()
    c.record({"total": 1.0}, slowest_read_seconds=0.1)
    c.failed()
    got = _series(c.render_lines())
    assert got["app_map_build_last_attempt_failed"] == 1.0
    assert got['app_map_build_seconds{phase="total"}'] == 1.0, "a failure erased the last good build's cost"
    assert got['app_map_builds_total{outcome="failed"}'] == 1.0
    c.record({"total": 3.0}, slowest_read_seconds=0.2)
    assert _series(c.render_lines())["app_map_build_last_attempt_failed"] == 0.0


def test_a_failure_alone_publishes_the_outcome_but_no_cost() -> None:
    c = _clock()
    c.failed()
    got = _series(c.render_lines())
    assert "app_map_build_last_timestamp_seconds" not in got
    assert got["app_map_build_last_attempt_failed"] == 1.0


def test_the_clock_is_owned_a_cancelled_queued_block_cannot_clear_another() -> None:
    """Two builds in flight; the second leaves (raises) first. The first is still in flight."""
    c = _clock()
    with c.running():
        with pytest.raises(RuntimeError), c.running():
            raise RuntimeError("cancelled while queued")
        assert "app_map_build_inflight_seconds" in _series(c.render_lines())
        assert c._running, "the other block's exit removed this block's entry"
    assert not c._running


def test_record_refuses_an_undeclared_phase_or_extra() -> None:
    c = _clock()
    with pytest.raises(ValueError, match="phase"):
        c.record({"total": 1.0, "mystery": 2.0}, slowest_read_seconds=0.0)
    with pytest.raises(ValueError, match="extras"):
        c.record({"total": 1.0})
    with pytest.raises(ValueError, match="extras"):
        c.record({"total": 1.0}, slowest_read_seconds=0.0, other=1.0)
    assert c.render_lines() == [], "a refused record published something"


@pytest.mark.parametrize(
    "kw",
    [
        {"prefix": "Bad-Name"},
        {"phases": ()},
        {"phases": ("a", "a")},
        {"phases": ("Bad",)},
        {"what": "  "},
        {"extras": {"x": " "}},
        {"extras": {"X y": "help"}},
    ],
    ids=["prefix", "no_phases", "dup_phases", "bad_phase", "blank_what", "blank_help", "bad_extra"],
)
def test_a_malformed_clock_is_refused(kw: dict[str, object]) -> None:
    args: dict[str, object] = {"prefix": "p", "what": "w", "phases": ("total",), "extras": None, **kw}
    with pytest.raises(ValueError, match="BuildClock"):
        BuildClock(args.pop("prefix"), **args)  # type: ignore[arg-type]


def test_reset_forgets_everything() -> None:
    c = _clock()
    c.record({"total": 1.0}, slowest_read_seconds=0.0)
    c.reset()
    assert c.render_lines() == []
    assert dict(c.extras) == EXTRAS and c.phases == ("total", "read")
