"""drift() and silent() each way, and the textfile prom_lines() writes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from platform_kit.jobs import LiveSchedule, ScheduleSpec
from platform_kit.jobs.judge import DEFAULT_GRACE, Change, Drift, Silence, drift, prom_lines, silent

NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


def spec(path: str = "f/x/a", **kw: object) -> ScheduleSpec:
    base: dict[str, object] = {
        "runnable": path,
        "is_flow": True,
        "cron": "0 0 * * * *",
        "timezone": "UTC",
        "enabled": True,
    }
    return ScheduleSpec(path, **{**base, **kw})  # type: ignore[arg-type]


def live(
    path: str = "f/x/a", next_at: datetime | None = NOW, paused: datetime | None = None, **kw: object
) -> LiveSchedule:
    return LiveSchedule(spec(path, **kw), next_at, paused)


# -- drift ------------------------------------------------------------------------------------------
def test_an_identical_set_is_clean() -> None:
    d = drift([spec(args={"a": 1})], [live(args={"a": 1})])
    assert d == Drift() and d.clean


def test_missing_extra_and_every_changed_field_are_reported_in_order() -> None:
    declared = [spec("f/x/a"), spec("f/x/gone"), spec("f/x/c", args={"a": 1})]
    have = [
        live("f/x/a", runnable="f/x/other", is_flow=False, cron="0 5 * * * *", timezone="Etc/UTC", enabled=False),
        live("f/x/new"),
        live("f/x/c", args={"a": 2}),
    ]
    d = drift(declared, have)
    assert not d.clean
    assert d.missing == ("f/x/gone",) and d.extra == ("f/x/new",)
    assert [(c.path, c.field) for c in d.changed] == [
        ("f/x/a", "runnable"),
        ("f/x/a", "is_flow"),
        ("f/x/a", "cron"),
        ("f/x/a", "timezone"),
        ("f/x/a", "enabled"),
        ("f/x/c", "args"),
    ]
    assert d.changed[-1] == Change("f/x/c", "args", {"a": 1}, {"a": 2})


def test_unknown_live_args_are_not_a_difference() -> None:
    assert drift([spec(args={"a": 1})], [live(args=None)]).clean


def test_a_duplicate_path_on_either_side_raises() -> None:
    with pytest.raises(ValueError, match="appears twice"):
        drift([spec(), spec()], [])
    with pytest.raises(ValueError, match="appears twice"):
        drift([], [live(), live()])


# -- silent -----------------------------------------------------------------------------------------
def test_silent_reads_the_queue_not_the_cron() -> None:
    rows = [
        live("f/x/queued", next_at=NOW + timedelta(days=6)),  # a weekly schedule, healthy
        live("f/x/late_ok", next_at=NOW - DEFAULT_GRACE),  # exactly at the grace line: not silent
        live("f/x/overdue", next_at=NOW - DEFAULT_GRACE - timedelta(seconds=1)),
        live("f/x/none", next_at=None),
        live("f/x/off", next_at=None, enabled=False),
        live("f/x/paused", next_at=None, paused=NOW + timedelta(hours=1)),
        live("f/x/pause_over", next_at=None, paused=NOW - timedelta(hours=1)),
    ]
    assert silent(rows, NOW) == [
        Silence("f/x/none", "no_next"),
        Silence("f/x/overdue", "overdue", NOW - DEFAULT_GRACE - timedelta(seconds=1)),
        Silence("f/x/pause_over", "no_next"),
    ]
    assert silent(rows[:2], NOW, grace=timedelta(0)) == [Silence("f/x/late_ok", "overdue", NOW - DEFAULT_GRACE)]


def test_silent_refuses_a_naive_now_and_a_negative_grace() -> None:
    with pytest.raises(ValueError, match="timezone"):
        silent([], NOW.replace(tzinfo=None))
    with pytest.raises(ValueError, match="negative"):
        silent([], NOW, grace=timedelta(seconds=-1))


# -- prom_lines -------------------------------------------------------------------------------------
def test_prom_lines_is_a_gauge_per_enabled_schedule_plus_counts_and_the_check_time() -> None:
    rows = [live("f/x/a"), live('f/x/q"b\\c\nd', next_at=None), live("f/x/off", enabled=False)]
    text = prom_lines(rows, silent(rows, NOW), NOW, prefix="demo_wm")
    samples = [ln for ln in text.splitlines() if not ln.startswith("#")]
    assert samples == [
        'demo_wm_schedule_silent{schedule="f/x/a"} 0',
        'demo_wm_schedule_silent{schedule="f/x/q\\"b\\\\c\\nd"} 1',
        "demo_wm_schedules_enabled 2",
        "demo_wm_schedules_silent 1",
        f"demo_wm_silent_checked_timestamp_seconds {int(NOW.timestamp())}",
    ]
    assert text.endswith("\n")
    assert "# TYPE demo_wm_schedule_silent gauge" in text


def test_a_silence_for_a_disabled_schedule_is_not_counted() -> None:
    rows = [live("f/x/off", enabled=False)]
    text = prom_lines(rows, [Silence("f/x/off", "no_next")], NOW, prefix="p")
    assert "p_schedules_silent 0" in text


def test_prom_lines_refuses_a_bad_prefix_and_a_naive_now() -> None:
    with pytest.raises(ValueError, match="not a Prometheus metric name"):
        prom_lines([], [], NOW, prefix="9bad-name")
    with pytest.raises(ValueError, match="timezone"):
        prom_lines([], [], NOW.replace(tzinfo=None), prefix="p")
