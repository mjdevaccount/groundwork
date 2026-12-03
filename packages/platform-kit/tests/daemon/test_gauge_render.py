"""daemon.gauges' text exposition: every row renders or is counted, never dropped silently."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from platform_kit.daemon.gauges import AgeSeries, exposition_line, render_rows

T0 = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.UTC)
AGE = AgeSeries("svc_gauge_age_s", "Seconds since this daemon last wrote.")


def row(name: str = "svc_tick_ts", daemon: str = "worker", labels: Any = None, value: Any = 1.0,
        age_s: float = 0.0) -> dict[str, Any]:  # fmt: skip
    return {"daemon": daemon, "name": name, "labels": {} if labels is None else labels, "value": value,
            "observed_at": T0 - dt.timedelta(seconds=age_s)}  # fmt: skip


def test_a_line_sorts_and_escapes_its_labels_and_spells_nan() -> None:
    assert exposition_line("m", {}, 2.0) == "m 2.0"
    assert exposition_line("m", {"b": "2", "a": 'x"y\\z\nw'}, float("nan")) == 'm{a="x\\"y\\\\z\\nw",b="2"} NaN'


def test_families_are_typed_sorted_and_keep_row_order() -> None:
    rows = [row("svc_b_total", value=3.0), row("svc_a", labels={"k": "2"}), row("svc_a", labels={"k": "1"})]
    lines, errors = render_rows(rows, now=T0)
    assert errors == 0
    assert lines == [
        "# TYPE svc_a gauge",
        'svc_a{daemon="worker",k="2"} 1.0',
        'svc_a{daemon="worker",k="1"} 1.0',
        "# TYPE svc_b_total counter",
        'svc_b_total{daemon="worker"} 3.0',
    ]


def test_the_age_is_per_daemon_off_its_newest_stored_row_and_live_rows_never_zero_it() -> None:
    rows = [row(age_s=30.0), row("svc_x", age_s=12.34), row(daemon="other", age_s=90.0)]
    live = [row("svc_lag", daemon="other", age_s=0.0)]
    lines, _ = render_rows(rows, now=T0, live=live, age=AGE)
    assert lines[-4:] == [
        f"# HELP {AGE.name} {AGE.help}",
        f"# TYPE {AGE.name} gauge",
        f'{AGE.name}{{daemon="other"}} 90.0',
        f'{AGE.name}{{daemon="worker"}} 12.3',
    ]
    assert 'svc_lag{daemon="other"} 1.0' in lines, "a live row joins its family"


def test_no_age_series_without_one_named_or_without_a_stored_row() -> None:
    assert not any("age" in ln for ln in render_rows([row()], now=T0)[0])
    only_live = render_rows([], now=T0, live=[row()], age=AGE)[0]
    assert only_live == ["# TYPE svc_tick_ts gauge", 'svc_tick_ts{daemon="worker"} 1.0']


def test_a_null_value_renders_nan_and_json_text_labels_decode() -> None:
    lines, errors = render_rows([row(value=None), row("svc_b", labels='{"r": "x"}')], now=T0)
    assert errors == 0
    assert 'svc_tick_ts{daemon="worker"} NaN' in lines and 'svc_b{daemon="worker",r="x"} 1.0' in lines


@pytest.mark.parametrize(
    "bad",
    [
        row(name="svc tick"),
        row(labels={"bad label": "x"}),
        row(labels=["r"]),
        row(value="many"),
        row(labels={"daemon": "forged"}),
        row(daemon="bad-daemon"),
        {**row(), "observed_at": "2026-12-03"},
    ],
)
def test_a_row_that_cannot_render_is_counted_reported_and_the_rest_still_render(bad: dict[str, Any]) -> None:
    seen: list[tuple[Any, Exception]] = []
    lines, errors = render_rows([bad, row(value=5.0)], now=T0, age=AGE, on_error=lambda r, e: seen.append((r, e)))
    assert errors == 1
    assert [r for r, _ in seen] == [bad]
    assert 'svc_tick_ts{daemon="worker"} 5.0' in lines
    assert render_rows([bad], now=T0)[1] == 1, "no on_error: still counted"


def test_now_defaults_to_the_wall_clock() -> None:
    lines, _ = render_rows([row()], age=AGE)
    assert float(lines[-1].split()[-1]) >= 0.0
