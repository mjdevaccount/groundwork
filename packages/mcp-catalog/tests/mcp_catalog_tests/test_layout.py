"""`mcp-catalog.toml`, the placeholder values, and the main checkout a worktree belongs to."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import layout
from mcp_catalog.errors import Blind
from mcp_catalog.layout import DEFAULT_AGENT_MARK, LAYOUT_FILE, Layout, Vars, expand, layout_vars, load_layout

if TYPE_CHECKING:
    import pathlib


def _toml(root: pathlib.Path, text: str) -> pathlib.Path:
    (root / LAYOUT_FILE).write_text(text, encoding="utf-8")
    return root


def test_a_minimal_layout_takes_every_default(tmp_path: pathlib.Path) -> None:
    got = load_layout(_toml(tmp_path, 'catalog = "c.yaml"\n'))
    assert got == Layout(root=tmp_path, catalog=tmp_path / "c.yaml")
    assert got.agent_mark == DEFAULT_AGENT_MARK


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("catalog = [unclosed", "does not parse"),
        ('baseline = "b.txt"\n', "`catalog` is required"),
        ('catalog = ""\n', "`catalog` must be a non-empty string"),
        ('catalog = "c"\nhooks = "h/*.py"\n', "`hooks` must be a list"),
        ('catalog = "c"\nhooks = [1]\n', "`hooks` must be a list"),
        ('catalog = "c"\nvars = 3\n', r"\[vars\] must map names to strings"),
        ('catalog = "c"\n[vars_from_file]\nx = 1\n', r"\[vars_from_file\] must map names to strings"),
    ],
)
def test_a_malformed_layout_is_blind(tmp_path: pathlib.Path, text: str, why: str) -> None:
    with pytest.raises(Blind, match=why):
        load_layout(_toml(tmp_path, text))


def test_rel_is_posix_and_an_outside_path_stays_whole(tmp_path: pathlib.Path) -> None:
    lay = Layout(root=tmp_path / "r", catalog=tmp_path / "r" / "c.yaml")
    assert lay.rel(tmp_path / "r" / "a" / "b.txt") == "a/b.txt"
    assert lay.rel(tmp_path / "elsewhere.txt") == (tmp_path / "elsewhere.txt").as_posix()


def test_vars_expand_built_ins_layout_vars_and_overrides(tmp_path: pathlib.Path) -> None:
    root = _toml(tmp_path, 'catalog = "c"\n[vars]\ntools_root = "{repo_root}/tools"\nname = "x"\n')
    got = layout_vars(load_layout(root), home=tmp_path / "home", overrides={"name": "y"})
    assert got["tools_root"] == f"{tmp_path.as_posix()}/tools"
    assert got["repos_root"] == tmp_path.parent.as_posix()
    assert (got["home"], got["name"]) == ((tmp_path / "home").as_posix(), "y")


def test_a_file_backed_value_is_read_once_and_a_missing_one_is_blind(tmp_path: pathlib.Path) -> None:
    (tmp_path / "cur.txt").write_text("\ufeff  build-7 \n", encoding="utf-8")
    v = Vars({"root": tmp_path.as_posix()}, {"cur": "{root}/cur.txt", "gone": "{root}/gone.txt"})
    assert expand("{cur}/app.dll", v) == "build-7/app.dll"
    (tmp_path / "cur.txt").unlink()
    assert expand("{cur}", v.copy()) == "build-7"  # the copy keeps what was read
    with pytest.raises(Blind, match=r"gone\.txt"):
        expand("{gone}", v)
    with pytest.raises(Blind, match=r"\{nope\} has no value"):
        expand("{nope}", v)


def _git(cwd: pathlib.Path, *a: str) -> None:
    ident = ["-c", "user.email=test@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(cwd), *ident, *a], check=True, capture_output=True)


def test_a_linked_worktree_resolves_to_its_main_checkout(tmp_path: pathlib.Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "seed")
    _git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    assert layout.main_checkout(tmp_path / "wt").resolve() == main.resolve()
    assert layout.main_checkout(main).resolve() == main.resolve()


def test_no_git_leaves_the_root_as_its_own_checkout(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise FileNotFoundError(2, "no git")

    monkeypatch.setattr(subprocess, "run", broken)
    assert layout.main_checkout(tmp_path) == tmp_path
