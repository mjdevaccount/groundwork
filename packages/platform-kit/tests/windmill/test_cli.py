"""The engine verbs of `python -m platform_kit.windmill`: 0 clean, 1 findings, 2 blind, and blind
prints nothing on stdout (a textfile written from `silent --prom` keeps its last real verdict)."""

from __future__ import annotations

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from platform_kit.jobs import LiveSchedule, ScheduleSpec
from platform_kit.testing.jobs import World
from platform_kit.windmill import __main__ as cli
from platform_kit.windmill.client import WindmillEngine

from .fake_server import TOKEN, WS, FakeWindmill

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ENGINE = ["--base-url", "http://wm.example.invalid", "--workspace", WS, "--token-env", "DEMO_WM_TOKEN"]


def spec(path: str, *, enabled: bool = True) -> ScheduleSpec:
    return ScheduleSpec(path, path, True, "0 0 * * * *", "UTC", enabled, {"n": 1})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World(version="v1.2.3")

    def factory(base_url: str, workspace: str, *, token_source: Callable[[], str]) -> WindmillEngine:
        return WindmillEngine(base_url, workspace, token_source=token_source, transport=FakeWindmill(w))

    monkeypatch.setattr(cli, "WindmillEngine", factory)
    monkeypatch.setenv("DEMO_WM_TOKEN", TOKEN)
    return w


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def soon() -> datetime:
    return datetime.now(UTC) + timedelta(hours=1)


def test_version(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "version", *ENGINE) == (0, "v1.2.3\n", "")


def test_schedules_is_one_json_object_per_line(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    at = soon()
    world.schedules = [LiveSchedule(spec("f/x/a"), at), LiveSchedule(spec("f/x/b"), None, at)]
    rc, out, _ = run(capsys, "schedules", *ENGINE)
    rows = [json.loads(line) for line in out.splitlines()]
    assert rc == 0
    assert rows[0] == {
        "path": "f/x/a",
        "runnable": "f/x/a",
        "is_flow": True,
        "cron": "0 0 * * * *",
        "timezone": "UTC",
        "enabled": True,
        "args": None,  # the listing never carries args: unknown
        "next_at": at.isoformat(),
        "paused_until": None,
    }
    assert rows[1]["next_at"] is None and rows[1]["paused_until"] == at.isoformat()


def test_schedules_with_unknown_args_print_null(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.schedules = [LiveSchedule(ScheduleSpec("f/x/a", "f/x/a", True, "c", "UTC", True), soon())]
    assert json.loads(run(capsys, "schedules", *ENGINE)[1])["args"] is None


def test_silent_clean_and_with_findings(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.schedules = [LiveSchedule(spec("f/x/a"), soon()), LiveSchedule(spec("f/x/off", enabled=False))]
    assert run(capsys, "silent", *ENGINE) == (0, "clean: 1 enabled schedules queued\n", "")
    late = datetime.now(UTC) - timedelta(hours=2)
    world.schedules += [LiveSchedule(spec("f/x/none")), LiveSchedule(spec("f/x/late"), late)]
    rc, out, _ = run(capsys, "silent", *ENGINE, "--grace-min", "60")
    assert rc == 1
    assert out.splitlines() == [f"SILENT f/x/late overdue {late.isoformat()}", "SILENT f/x/none no_next"]


def test_silent_prom_prints_the_textfile_on_findings_too(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.schedules = [LiveSchedule(spec("f/x/none"))]
    rc, out, _ = run(capsys, "silent", *ENGINE, "--prom", "demo_wm")
    assert rc == 1
    assert 'demo_wm_schedule_silent{schedule="f/x/none"} 1' in out.splitlines()
    assert out.endswith("\n") and "demo_wm_silent_checked_timestamp_seconds " in out


def test_blind_is_exit_2_with_nothing_on_stdout(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.blind = "unreachable"
    rc, out, err = run(capsys, "silent", *ENGINE, "--prom", "demo_wm")
    assert (rc, out) == (2, "")
    assert "BLIND unreachable" in err


def test_a_missing_token_variable_is_blind(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEMO_WM_TOKEN")
    rc, out, err = run(capsys, "version", *ENGINE)
    assert (rc, out) == (2, "") and "BLIND auth" in err


def test_the_token_can_come_from_stdin(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{TOKEN}\nignored\n"))
    argv = ["version", "--base-url", "http://wm.example.invalid", "--workspace", WS, "--token-stdin"]
    assert run(capsys, *argv) == (0, "v1.2.3\n", "")


def test_a_bad_argument_value_is_exit_2(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, "silent", *ENGINE, "--grace-min", "-5")
    assert (rc, out) == (2, "") and "--grace-min" in err


def test_a_bad_base_url_is_exit_2(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_WM_TOKEN", TOKEN)
    rc, _, err = run(capsys, "version", "--base-url", "nope", *ENGINE[2:])
    assert rc == 2 and "base_url" in err


# -- drift ------------------------------------------------------------------------------------------
def tree(root: Path, *paths: str) -> Path:
    for p in paths:
        f = root / f"{p}.schedule.yaml"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            f"args: {{n: 1}}\nenabled: true\nis_flow: true\nschedule: 0 0 * * * *\nscript_path: {p}\ntimezone: UTC\n",
            encoding="utf-8",
        )
    return root


def test_drift_clean_findings_and_include(world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    root = tree(tmp_path, "f/x/a", "u/me/b")
    world.schedules = [LiveSchedule(spec("f/x/a"), soon()), LiveSchedule(spec("u/me/b"), soon())]
    assert run(capsys, "drift", *ENGINE, "--tree", str(root)) == (0, "clean: 2 schedules\n", "")
    world.schedules = [LiveSchedule(spec("f/x/a", enabled=False)), LiveSchedule(spec("g/other/c"))]
    rc, out, _ = run(capsys, "drift", *ENGINE, "--tree", str(root))
    assert rc == 1
    assert out.splitlines() == ["MISSING u/me/b", "EXTRA g/other/c", "CHANGED f/x/a enabled: True -> False"]
    rc, out, _ = run(capsys, "drift", *ENGINE, "--tree", str(root), "--include", "u/")
    assert (rc, out) == (1, "MISSING u/me/b\n")


def test_drift_on_an_empty_tree_is_blind(world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rc, out, err = run(capsys, "drift", *ENGINE, "--tree", str(tmp_path))
    assert (rc, out) == (2, "") and "no .schedule.yaml file" in err


def test_drift_without_the_extra_is_blind(
    world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "platform_kit.windmill.tree", None)
    rc, out, err = run(capsys, "drift", *ENGINE, "--tree", str(tmp_path))
    assert (rc, out) == (2, "") and "needs the [windmill] extra" in err


@pytest.mark.parametrize("grace", ["inf", "nan", "1e20", "100000"])
def test_a_grace_that_is_not_a_bounded_number_is_exit_2(
    world: World, capsys: pytest.CaptureFixture[str], grace: str
) -> None:
    world.schedules = [LiveSchedule(spec("f/x/a"), soon())]
    rc, out, err = run(capsys, "silent", *ENGINE, "--grace-min", grace)
    assert (rc, out) == (2, "") and "--grace-min" in err


def test_silent_on_an_empty_workspace_is_blind_unless_allowed(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, "silent", *ENGINE, "--prom", "demo_wm")
    assert (rc, out) == (2, "") and "BLIND empty" in err
    rc, out, _ = run(capsys, "silent", *ENGINE, "--allow-empty")
    assert (rc, out) == (0, "clean: 0 enabled schedules queued\n")


def test_a_crash_is_blind_never_findings(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> list[LiveSchedule]:
        raise RuntimeError("a bug")

    monkeypatch.setattr(WindmillEngine, "schedules", boom)
    rc, out, err = run(capsys, "silent", *ENGINE, "--prom", "demo_wm")
    assert (rc, out) == (2, "") and "BLIND crashed" in err and "RuntimeError: a bug" in err


def test_drift_on_an_unreadable_schedule_file_is_blind(
    world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "f" / "x" / "a.schedule.yaml").mkdir(parents=True)  # a directory with the suffix
    rc, out, err = run(capsys, "drift", *ENGINE, "--tree", str(tmp_path))
    assert (rc, out) == (2, "") and "cannot be read" in err


def test_a_copy_that_crashes_is_blind_never_drift(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    root = tmp_path / "a-file"
    root.write_text("not a directory", encoding="utf-8")
    rc, out, err = run(capsys, "copy", "post_admin_run", str(root), "u/a/b")
    assert (rc, out) == (2, "") and "BLIND crashed" in err
