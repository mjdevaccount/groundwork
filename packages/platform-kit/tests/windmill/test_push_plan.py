"""`windmill.push_plan` and its `push-plan` / `diff-signs` verbs: a dry-run plan read item by item.

The cases are the ones a per-file reading got wrong: a step dropped from an in-tree flow is a TREE
change (archiving the flow for it would take down a live one), and a gone flow's inline scripts fold
into its one row (unfolded, they read as tree changes and nothing could ever be archived)."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

from platform_kit.windmill.push_plan import Change, Plan, PlanUnreadable, Row, classify, diff_signs, parse

from .cli_harness import run


def plan(*changes: tuple[str, str]) -> dict[str, object]:
    return {"success": True, "total": len(changes), "changes": [{"type": t, "path": p} for t, p in changes]}


def tree(root: Path, *files: str) -> Path:
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("", encoding="utf-8")
    return root


# --- parse -----------------------------------------------------------------------------------------


def test_parse_reads_the_cli_result() -> None:
    got = parse(plan(("edited", "u/a/x.flow/flow.yaml")))
    assert got == Plan(1, (Change("edited", "u/a/x.flow/flow.yaml"),))


def test_parse_empty_plan_is_total_zero() -> None:
    assert parse(plan()) == Plan(0, ())


def test_parse_tolerates_extra_keys() -> None:
    result = {**plan(("edited", "a.py")), "warning": "w"}
    result["changes"][0]["extra"] = 1  # type: ignore[index]
    assert parse(result) == Plan(1, (Change("edited", "a.py"),))


@pytest.mark.parametrize(
    "bad",
    [
        [],
        "nope",
        {"success": False, "total": 0, "changes": []},
        {"total": 0, "changes": []},
        {"success": True, "total": "0", "changes": []},
        {"success": True, "total": True, "changes": [{}]},
        {"success": True, "total": 0, "changes": {}},
        {"success": True, "total": 2, "changes": [{"type": "edited", "path": "a"}]},
        {"success": True, "total": 1, "changes": ["a"]},
        {"success": True, "total": 1, "changes": [{"type": "deleted", "path": None}]},
        {"success": True, "total": 1, "changes": [{"type": 3, "path": "a"}]},
        {"success": True, "total": 1, "changes": [{"path": "a"}]},
    ],
)
def test_parse_refuses_anything_else(bad: object) -> None:
    with pytest.raises(PlanUnreadable):
        parse(bad)


# --- classify --------------------------------------------------------------------------------------


def test_adds_and_edits_are_changes_in_plan_order(tmp_path: Path) -> None:
    p = parse(plan(("edited", "u/a/b.flow/flow.yaml"), ("added", "u/a/a.py")))
    assert classify(p, tmp_path) == [
        Row("change", "u/a/b.flow/flow.yaml", "edited"),
        Row("change", "u/a/a.py", "added"),
    ]


@pytest.mark.parametrize("suffix", [".flow", "__flow"])
def test_gone_flow_folds_its_inline_files_into_one_row(tmp_path: Path, suffix: str) -> None:
    p = parse(
        plan(
            ("deleted", f"u/a/gone{suffix}/flow.yaml"),
            ("deleted", f"u/a/gone{suffix}/a.inline_script.py"),
            ("deleted", f"u/a/gone{suffix}/a.inline_script.lock"),
        )
    )
    assert classify(p, tree(tmp_path, "u/a/other.py")) == [Row("flow", "u/a/gone")]


def test_step_dropped_from_an_in_tree_flow_is_a_file_not_the_flow(tmp_path: Path) -> None:
    t = tree(tmp_path, "u/a/kept.flow/flow.yaml")
    p = parse(plan(("edited", "u/a/kept.flow/flow.yaml"), ("deleted", "u/a/kept.flow/old_step.inline_script.py")))
    assert classify(p, t) == [
        Row("change", "u/a/kept.flow/flow.yaml", "edited"),
        Row("file", "u/a/kept.flow/old_step.inline_script.py"),
    ]


@pytest.mark.parametrize("suffix", [".flow", "__flow"])
def test_flow_yaml_deleted_while_the_flow_dir_is_in_the_tree_is_a_file(tmp_path: Path, suffix: str) -> None:
    t = tree(tmp_path, f"u/a/kept{suffix}/step.py")
    p = parse(plan(("deleted", f"u/a/kept{suffix}/flow.yaml")))
    assert classify(p, t) == [Row("file", f"u/a/kept{suffix}/flow.yaml")]


def test_flow_dir_in_the_tree_in_the_other_form_still_keeps_the_flow(tmp_path: Path) -> None:
    t = tree(tmp_path, "u/a/kept__flow/flow.yaml")
    p = parse(plan(("deleted", "u/a/kept.flow/flow.yaml")))
    assert classify(p, t) == [Row("file", "u/a/kept.flow/flow.yaml")]


def test_gone_script_folds_its_code_and_lock(tmp_path: Path) -> None:
    p = parse(
        plan(
            ("deleted", "u/a/probe.script.yaml"),
            ("deleted", "u/a/probe.py"),
            ("deleted", "u/a/probe.script.lock"),
        )
    )
    assert classify(p, tmp_path) == [Row("script", "u/a/probe")]


def test_script_yaml_deleted_while_its_code_is_in_the_tree_is_a_file(tmp_path: Path) -> None:
    t = tree(tmp_path, "u/a/probe.py")
    p = parse(plan(("deleted", "u/a/probe.script.yaml")))
    assert classify(p, t) == [Row("file", "u/a/probe.script.yaml")]


def test_script_language_change_is_a_file(tmp_path: Path) -> None:
    t = tree(tmp_path, "u/a/lang.ts", "u/a/lang.script.yaml")
    p = parse(plan(("added", "u/a/lang.ts"), ("deleted", "u/a/lang.py")))
    assert classify(p, t) == [Row("change", "u/a/lang.ts", "added"), Row("file", "u/a/lang.py")]


def test_schedule_and_trigger_are_items(tmp_path: Path) -> None:
    p = parse(
        plan(
            ("deleted", "u/a/llm.flow/flow.yaml"),
            ("deleted", "u/a/old_sched.schedule.yaml"),
            ("deleted", "u/a/hook.http_trigger.yaml"),
        )
    )
    assert classify(p, tmp_path) == [
        Row("flow", "u/a/llm"),
        Row("schedule", "u/a/old_sched"),
        Row("trigger", "u/a/hook"),
    ]


def test_schedule_or_trigger_file_inside_an_in_tree_flow_is_a_file(tmp_path: Path) -> None:
    t = tree(tmp_path, "u/a/kept.flow/flow.yaml")
    p = parse(plan(("deleted", "u/a/kept.flow/x.schedule.yaml"), ("deleted", "u/a/kept.flow/y.http_trigger.yaml")))
    assert [r.kind for r in classify(p, t)] == ["file", "file"]


def test_deletes_dedupe_in_first_seen_order(tmp_path: Path) -> None:
    p = parse(
        plan(
            ("deleted", "u/a/s.schedule.yaml"), ("deleted", "u/a/g.flow/flow.yaml"), ("deleted", "u/a/s.schedule.yaml")
        )
    )
    assert classify(p, tmp_path) == [Row("schedule", "u/a/s"), Row("flow", "u/a/g")]


def test_listdir_is_injectable() -> None:
    p = parse(plan(("deleted", "u/a/kept.flow/flow.yaml")))
    seen: list[str] = []

    def ls(d: str) -> list[str]:
        seen.append(d)
        return ["kept.flow"]

    assert classify(p, Path("/nonexistent"), listdir=ls) == [Row("file", "u/a/kept.flow/flow.yaml")]
    assert seen == ["u/a"]


def test_an_unreadable_directory_raises_never_reads_as_gone() -> None:
    p = parse(plan(("deleted", "u/a/kept.flow/flow.yaml")))

    def ls(d: str) -> list[str]:
        raise PermissionError(13, "denied", d)

    with pytest.raises(PermissionError):
        classify(p, Path("/t"), listdir=ls)


def test_a_missing_directory_is_gone(tmp_path: Path) -> None:
    p = parse(plan(("deleted", "u/a/x.flow/flow.yaml"), ("deleted", "u/b/y.script.yaml")))
    assert classify(p, tree(tmp_path, "u/a/z.py")) == [Row("flow", "u/a/x"), Row("script", "u/b/y")]


# --- diff_signs ------------------------------------------------------------------------------------


def test_diff_signs_colour_to_sign_and_carry_across_lines() -> None:
    lines = [
        "~ flow u/a/demo.flow/flow.yaml\n",
        "          count: 30\n",
        "\x1b[0m\x1b[32m          jitter: null\n",
        "          still green\n",
        "\x1b[0m\x1b[31m          gone: 1\n",
        "\x1b[0m\x1b[37m          seconds: 2\n",
    ]
    assert list(diff_signs(lines)) == [
        "  ~ flow u/a/demo.flow/flow.yaml",
        "            count: 30",
        "+           jitter: null",
        "+           still green",
        "-           gone: 1",
        "            seconds: 2",
    ]


def test_diff_signs_reset_and_compound_codes() -> None:
    assert list(diff_signs(["\x1b[1;32madd\x1b[39m\n", "plain\n", "\x1b[31mx\x1b[m\n", "after\n"])) == [
        "+ add",
        "  plain",
        "- x",
        "  after",
    ]


# --- CLI -------------------------------------------------------------------------------------------


def write(tmp_path: Path, obj: object) -> str:
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(obj), encoding="utf-8")
    return str(f)


def test_cli_push_plan_total(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = write(tmp_path, plan(("edited", "a.py"), ("added", "b.py")))
    assert run(capsys, "push-plan", f) == (0, "2\n", "")


def test_cli_push_plan_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    t = tree(tmp_path / "wm", "u/a/kept.flow/flow.yaml")
    f = write(
        tmp_path,
        plan(
            ("edited", "u/a/kept.flow/flow.yaml"),
            ("deleted", "u/a/kept.flow/old.inline_script.py"),
            ("deleted", "u/a/gone.flow/flow.yaml"),
            ("deleted", "u/a/s.schedule.yaml"),
        ),
    )
    rc, out, err = run(capsys, "push-plan", f, "--tree", str(t))
    assert (rc, err) == (0, "")
    assert out.splitlines() == [
        "change edited u/a/kept.flow/flow.yaml",
        "file u/a/kept.flow/old.inline_script.py",
        "flow u/a/gone",
        "schedule u/a/s",
    ]


@pytest.mark.parametrize("content", ["not json", json.dumps({"success": False}), json.dumps(plan()) + "x"])
def test_cli_push_plan_unreadable_is_blind_and_silent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    f = tmp_path / "plan.json"
    f.write_text(content, encoding="utf-8")
    rc, out, err = run(capsys, "push-plan", str(f))
    assert (rc, out) == (2, "")
    assert "BLIND" in err


def test_cli_push_plan_missing_file_is_blind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, "push-plan", str(tmp_path / "absent.json"))
    assert (rc, out) == (2, "")
    assert "BLIND" in err


def test_cli_push_plan_missing_tree_is_blind_not_live_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = write(tmp_path, plan(("deleted", "u/a/kept.flow/flow.yaml")))
    rc, out, err = run(capsys, "push-plan", f, "--tree", str(tmp_path / "no-tree"))
    assert (rc, out) == (2, "")
    assert "not a directory" in err


def test_cli_diff_signs_filters_stdin(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("ctx\n\x1b[32mnew\n\x1b[0mback\n"))
    assert run(capsys, "diff-signs") == (0, "  ctx\n+ new\n  back\n", "")


def test_cli_push_plan_unlistable_dir_is_blind_and_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t = tree(tmp_path / "wm", "u/a/kept.flow/flow.yaml")
    f = write(tmp_path, plan(("edited", "u/b/x.py"), ("deleted", "u/a/kept.flow/flow.yaml")))

    def denied(path: object) -> list[str]:
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(os, "listdir", denied)
    rc, out, err = run(capsys, "push-plan", f, "--tree", str(t))
    assert (rc, out) == (2, "")
    assert "BLIND" in err


def test_cli_diff_signs_undecodable_stdin_is_blind_and_silent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = io.TextIOWrapper(io.BytesIO(b"fine" + bytes([10, 0xFF, 10])), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", raw)
    rc, out, err = run(capsys, "diff-signs")
    assert (rc, out) == (2, "")
    assert "BLIND" in err


def test_cli_diff_signs_keeps_a_carriage_return_in_its_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a" + chr(13) + "b" + chr(10)))
    assert run(capsys, "diff-signs") == (0, "  a" + chr(13) + "b" + chr(10), "")


def test_cli_diff_signs_last_line_without_newline_and_empty_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("ctx"))
    assert run(capsys, "diff-signs") == (0, "  ctx" + chr(10), "")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert run(capsys, "diff-signs") == (0, "", "")
