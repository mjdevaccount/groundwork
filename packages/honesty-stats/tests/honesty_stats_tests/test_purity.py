"""The package is numpy and scipy: every import is the standard library, numpy, scipy or the package.

It scores and never fits, so no learning library enters. The check reads the source, so a new
import is caught the moment it is written, and the installed metadata, which is what a consumer's
resolver pulls in.
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys
from importlib.metadata import requires

import honesty_stats

ALLOWED_THIRD_PARTY = frozenset({"numpy", "scipy"})
PACKAGE = pathlib.Path(honesty_stats.__file__).parent


def _top_level_imports(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def test_every_import_is_stdlib_numpy_scipy_or_the_package() -> None:
    files = sorted(PACKAGE.rglob("*.py"))
    assert len(files) >= 10, f"source walk found only {files} under {PACKAGE}"
    allowed = set(sys.stdlib_module_names) | ALLOWED_THIRD_PARTY | {"honesty_stats", "__future__"}
    offenders = {
        f"{path.relative_to(PACKAGE)}: {name}"
        for path in files
        for name in _top_level_imports(path)
        if name not in allowed
    }
    assert not offenders, f"imports outside stdlib + numpy + scipy: {sorted(offenders)}"


def test_the_checker_sees_a_forbidden_import(tmp_path: pathlib.Path) -> None:
    """The guard can fire: a file importing a learning library is reported."""
    bad = tmp_path / "bad.py"
    bad.write_text("import sklearn\nfrom arch import bootstrap\nfrom . import sibling\n", encoding="utf-8")
    assert _top_level_imports(bad) == {"sklearn", "arch"}


def test_the_distribution_declares_numpy_and_scipy_and_nothing_else() -> None:
    names = {re.split(r"[\s;<>=!~\[]", req, maxsplit=1)[0] for req in requires("honesty-stats") or []}
    assert names == {"numpy", "scipy"}, names
