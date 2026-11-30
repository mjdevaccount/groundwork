"""read_tree() reads `wmill sync`'s schedule files, and refuses a tree it cannot compare."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from platform_kit.jobs import ScheduleSpec
from platform_kit.windmill.tree import TreeError, read_tree

if TYPE_CHECKING:
    from pathlib import Path

GOOD = """# a comment the engine never sees
args: {n: 1}
cron_version: v2
email: someone@example.invalid
enabled: true
is_flow: true
no_flow_overlap: false
schedule: 0 35 16 * * 1-5
script_path: f/team/nightly
timezone: Etc/UTC
"""


def put(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_a_tree_reads_as_sorted_specs_keyed_by_file_path(tmp_path: Path) -> None:
    put(tmp_path, "u/admin/b.schedule.yaml", GOOD.replace("args: {n: 1}", "args:"))
    put(tmp_path, "f/team/nightly.schedule.yaml", GOOD)
    put(tmp_path, "f/team/nightly.flow/flow.yaml", "not: a schedule\n")
    assert read_tree(tmp_path) == [
        ScheduleSpec("f/team/nightly", "f/team/nightly", True, "0 35 16 * * 1-5", "Etc/UTC", True, {"n": 1}),
        ScheduleSpec("u/admin/b", "f/team/nightly", True, "0 35 16 * * 1-5", "Etc/UTC", True, {}),
    ]
    assert [s.path for s in read_tree(tmp_path, include=["u/"])] == ["u/admin/b"]


def test_missing_args_read_as_empty(tmp_path: Path) -> None:
    put(tmp_path, "f/a.schedule.yaml", GOOD.replace("args: {n: 1}\n", ""))
    assert read_tree(tmp_path)[0].args == {}


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("a: [unclosed\n", "not YAML"),
        ("- a list\n", "not a mapping"),
        (GOOD.replace("args: {n: 1}", "args: [1]"), "args is not a mapping"),
        (GOOD.replace("enabled: true", "enabled: maybe"), "enabled is missing or not a bool"),
        (GOOD.replace("timezone: Etc/UTC\n", ""), "timezone is missing"),
    ],
)
def test_a_malformed_file_is_refused_by_name(tmp_path: Path, text: str, detail: str) -> None:
    put(tmp_path, "f/a.schedule.yaml", text)
    with pytest.raises(TreeError, match=detail):
        read_tree(tmp_path)


def test_an_absent_or_empty_tree_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TreeError, match="not a directory"):
        read_tree(tmp_path / "nope")
    with pytest.raises(TreeError, match=r"no \.schedule\.yaml file$"):
        read_tree(tmp_path)
    put(tmp_path, "f/a.schedule.yaml", GOOD)
    with pytest.raises(TreeError, match="under u/, g/"):
        read_tree(tmp_path, include=["u/", "g/"])
