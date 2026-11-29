"""The floor packages are pure: every import is the standard library, the package's declared
third-party set, or the package itself.

That rule is what makes a floor package safe for any library to depend on. `primitives-kit` is
the standard library and pydantic; `honesty-stats` is numpy and scipy (it scores and never fits,
so no learning library enters). The check reads the source, so a new import anywhere in the
package is caught the moment it is written, and the installed metadata, which is what a
consumer's resolver actually pulls in. import-linter's contracts hold the first-party edges; this
holds the third-party ones, which no contract can list.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
import re
import sys
from importlib.metadata import requires

import pytest

#: distribution -> (import name, the third-party packages it may import and declare)
FLOOR: dict[str, tuple[str, frozenset[str]]] = {
    "primitives-kit": ("primitives_kit", frozenset({"pydantic"})),
    "honesty-stats": ("honesty_stats", frozenset({"numpy", "scipy"})),
}


def _top_level_imports(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


@pytest.mark.parametrize("dist", sorted(FLOOR))
def test_every_import_is_stdlib_the_declared_set_or_the_package(dist: str) -> None:
    module, third_party = FLOOR[dist]
    root = pathlib.Path(importlib.import_module(module).__file__ or "").parent
    files = sorted(root.rglob("*.py"))
    assert files, f"no source found under {root}"
    allowed = set(sys.stdlib_module_names) | third_party | {module, "__future__"}
    offenders = {
        f"{p.relative_to(root)}: {name}" for p in files for name in _top_level_imports(p) if name not in allowed
    }
    assert not offenders, f"{dist} imports outside stdlib + {sorted(third_party)}: {sorted(offenders)}"


@pytest.mark.parametrize("dist", sorted(FLOOR))
def test_the_distribution_declares_its_set_and_nothing_else(dist: str) -> None:
    names = {re.split(r"[\s;<>=!~\[]", req, maxsplit=1)[0] for req in requires(dist) or []}
    assert names == FLOOR[dist][1], names


def test_the_checker_sees_a_forbidden_import(tmp_path: pathlib.Path) -> None:
    """The guard can fire: absolute imports are reported, a relative one is the package's own."""
    bad = tmp_path / "bad.py"
    bad.write_text("import sklearn\nfrom sqlalchemy import text\nfrom . import sibling\n", encoding="utf-8")
    assert _top_level_imports(bad) == {"sklearn", "sqlalchemy"}
