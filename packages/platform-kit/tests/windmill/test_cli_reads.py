"""The 0.9 read verbs of `python -m platform_kit.windmill`: each prints what the engine answered as
JSON and judges nothing, so it exits 0, or 2 when blind with nothing on stdout."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from platform_kit.testing.jobs import World, sample_world
from platform_kit.windmill import __main__ as cli
from platform_kit.windmill.client import WindmillEngine

from .fake_server import TOKEN, WS, FakeWindmill

if TYPE_CHECKING:
    from collections.abc import Callable

ENGINE = ["--base-url", "http://wm.example.invalid", "--workspace", WS, "--token-env", "DEMO_WM_TOKEN"]
T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = sample_world()

    def factory(base_url: str, workspace: str, *, token_source: Callable[[], str]) -> WindmillEngine:
        return WindmillEngine(base_url, workspace, token_source=token_source, transport=FakeWindmill(w))

    monkeypatch.setattr(cli, "WindmillEngine", factory)
    monkeypatch.setenv("DEMO_WM_TOKEN", TOKEN)
    return w


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def lines(out: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in out.splitlines()]


def test_schedule_prints_one_spec_with_args(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, "schedule", *ENGINE, "f/demo/b")
    assert rc == 0
    assert lines(out) == [
        {
            "path": "f/demo/b",
            "runnable": "f/demo/b",
            "is_flow": True,
            "cron": "0 0 * * * *",
            "timezone": "UTC",
            "enabled": False,
            "args": {},
        }
    ]


def test_a_missing_schedule_is_blind(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, "schedule", *ENGINE, "f/demo/missing")
    assert (rc, out) == (2, "")
    assert "BLIND not_found" in err


def test_runnables_one_per_line_inputs_null(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, "runnables", *ENGINE)
    rows = lines(out)
    assert rc == 0
    assert [(r["path"], r["is_flow"]) for r in rows] == [
        ("f/demo/a", True),
        ("f/demo/a", False),
        ("f/demo/b", True),
        ("f/demo/c", True),
    ]
    assert all(r["inputs"] is None for r in rows)
    assert rows[0]["edited_at"] == (T0 - timedelta(days=1)).isoformat()
    assert rows[3]["edited_at"] is None


@pytest.mark.parametrize(
    ("flag", "want"), [("--flow", {"n": {"type": "integer", "default": 1}}), ("--script", {"x": {"type": "string"}})]
)
def test_runnable_reads_its_inputs(world: World, capsys: pytest.CaptureFixture[str], flag: str, want: object) -> None:
    rc, out, _ = run(capsys, "runnable", *ENGINE, "f/demo/a", flag)
    assert rc == 0
    assert lines(out)[0]["inputs"] == want


def test_runs_since_filters_and_levels(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, "runs", *ENGINE, "--since", T0.isoformat(), "--runnable", "f/demo/a")
    assert rc == 0
    assert [r["id"] for r in lines(out)] == ["run-3", "run-1"]
    assert lines(out)[0] == {
        "id": "run-3",
        "state": "success",
        "runnable": "f/demo/a",
        "schedule": "f/demo/a",
        "parent": None,
        "created_at": (T0 + timedelta(minutes=3)).isoformat(),
        "started_at": (T0 + timedelta(minutes=3)).isoformat(),
        "ended_at": (T0 + timedelta(minutes=3, seconds=5)).isoformat(),
    }
    _, out, _ = run(capsys, "runs", *ENGINE, "--since", T0.isoformat(), "--schedule", "f/demo/b")
    assert [r["id"] for r in lines(out)] == ["run-2"]
    _, out, _ = run(capsys, "runs", *ENGINE, "--since", T0.isoformat(), "--all-levels")
    assert [r["id"] for r in lines(out)] == ["run-4", "run-3", "run-2", "run-1"]


def test_runs_with_none_print_nothing_and_exit_0(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "runs", *ENGINE, "--hours", "1") == (0, "", "")


@pytest.mark.parametrize(
    "window",
    [["--since", "2026-01-05T12:00:00"], ["--since", "yesterday"], ["--hours", "0"], ["--hours", "nan"]],
    ids=["naive", "not-iso", "zero-hours", "nan-hours"],
)
def test_a_bad_window_is_exit_2(world: World, capsys: pytest.CaptureFixture[str], window: list[str]) -> None:
    rc, out, _ = run(capsys, "runs", *ENGINE, *window)
    assert (rc, out) == (2, "")


def test_result_prints_the_stored_json(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "result", *ENGINE, "run-1") == (0, '{"ok": true}\n', "")
    rc, out, err = run(capsys, "result", *ENGINE, "run-404")
    assert (rc, out) == (2, "")
    assert "not_found" in err
