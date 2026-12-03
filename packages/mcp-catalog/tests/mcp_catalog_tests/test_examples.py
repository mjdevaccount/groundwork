"""The worked example under `examples/` checks clean and renders exactly the committed golden files.

A renderer change that alters any client's config shows up here as a diff against a file a reviewer
reads, never silently in a user's config. Each golden is also proven able to fail: a one-byte edit
to the catalog turns the comparison red.
"""

from __future__ import annotations

import json
import pathlib
import shutil

import pytest

from mcp_catalog import cli
from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS

EXAMPLES = pathlib.Path(__file__).resolve().parents[2] / "examples"
GOLDEN = EXAMPLES / "golden"
SETS = ["--set", "tools_root=/opt/tools", "--set", "home=/home/user"]

#: (golden file, argv) -- one row per committed render.
RENDERS = [
    ("claude_code.notes.json", ["render", "--client", "claude_code", "--server", "notes", *SETS]),
    ("claude_code.weather.json", ["render", "--client", "claude_code", "--server", "weather", *SETS]),
    ("claude_desktop.json", ["render", "--client", "claude_desktop", *SETS]),
    ("gateway.hub.json", ["render-gateway", "--server", "hub"]),
]
CHARTERS = ["researcher.md", "editor.md"]


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> pathlib.Path:
    """A private copy of the example repository, so a test may break it."""
    dst = tmp_path / "examples"
    shutil.copytree(EXAMPLES, dst, ignore=shutil.ignore_patterns("golden"))
    return dst


def _run(root: pathlib.Path, argv: list[str]) -> tuple[int, str]:
    lines: list[str] = []
    rc = cli.guarded(lambda: cli.main(argv, root=root, out=lines.append))
    return rc, "".join(f"{ln}\n" for ln in lines)


def test_example_checks_clean(repo: pathlib.Path) -> None:
    rc, text = _run(repo, ["check"])
    assert rc == EXIT_CLEAN, text
    assert "0 finding(s)" in text


@pytest.mark.parametrize(("golden", "argv"), RENDERS, ids=[g for g, _ in RENDERS])
def test_render_matches_golden(repo: pathlib.Path, golden: str, argv: list[str]) -> None:
    rc, text = _run(repo, argv)
    assert rc == EXIT_CLEAN, text
    assert text == (GOLDEN / golden).read_text(encoding="utf-8")


@pytest.mark.parametrize("charter", CHARTERS)
def test_charter_render_matches_golden(repo: pathlib.Path, charter: str) -> None:
    argv = ["render-charter", "--charter-file", str(repo / "agents" / charter), "--check", str(GOLDEN / charter), *SETS]
    rc, text = _run(repo, argv)
    assert rc == EXIT_CLEAN, text
    assert "current" in text


def test_golden_comparison_can_fail(repo: pathlib.Path) -> None:
    catalog = repo / "catalog.yaml"
    catalog.write_text(catalog.read_text(encoding="utf-8").replace("notes-server", "notes-srv"), encoding="utf-8")
    _, text = _run(repo, RENDERS[0][1])
    assert text != (GOLDEN / RENDERS[0][0]).read_text(encoding="utf-8")


def test_charter_golden_comparison_can_fail(repo: pathlib.Path) -> None:
    argv = ["render-charter", "--charter-file", str(repo / "agents" / "researcher.md")]
    argv += ["--check", str(GOLDEN / "researcher.md"), *SETS]
    rc, text = _run(repo, argv)
    assert rc == EXIT_CLEAN, text  # the researcher's own golden: current
    catalog = repo / "catalog.yaml"
    old = 'command: "{tools_root}/files-server"'
    assert old in catalog.read_text(encoding="utf-8")
    catalog.write_text(catalog.read_text(encoding="utf-8").replace(old, 'command: "{tools_root}/files-srv"'), "utf-8")
    rc, text = _run(repo, argv)
    assert rc == EXIT_FINDINGS, text  # one changed launch command: the same golden now differs
    assert "DIFFERS" in text


def test_gateway_golden_allows_only_live_tools() -> None:
    rules = json.loads((GOLDEN / "gateway.hub.json").read_text(encoding="utf-8"))["mcpAuthorization"]["rules"]
    assert not any("delete" in r for r in rules)  # a retired tool is never served
    assert len(rules) == 2  # one rule per target


def test_example_check_fires_on_a_bad_hook(repo: pathlib.Path) -> None:
    (repo / "hooks" / "typo.py").write_text('ASK = {"mcp__notes__notes_remove_entry"}\n', encoding="utf-8")
    rc, text = _run(repo, ["check"])
    assert rc == EXIT_FINDINGS, text
    assert "notes_remove_entry" in text


def test_example_check_is_blind_without_its_catalog(repo: pathlib.Path) -> None:
    (repo / "catalog.yaml").unlink()
    rc, _ = _run(repo, ["check"])
    assert rc == EXIT_BLIND
