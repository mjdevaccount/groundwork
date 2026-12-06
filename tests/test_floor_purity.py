"""The floor packages are pure: every import is the standard library, the package's declared
third-party set, or the package itself.

That rule is what makes a floor package safe for any library to depend on. `primitives-kit` is
the standard library and pydantic; `honesty-stats` is numpy and scipy (it scores and never fits,
so no learning library enters). The check reads the source, so a new import anywhere in the
package is caught the moment it is written, and the installed metadata, which is what a
consumer's resolver actually pulls in. import-linter's contracts hold the first-party edges; this
holds the third-party ones, which no contract can list.

An EXTRA's package (honesty-stats' `[arch]`) may be imported only INSIDE a function: a module-level
import, even under `if TYPE_CHECKING:`, would make the core's import need it. The metadata must
declare it under that extra and nowhere in the core requirements.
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
    "serve-profiles": ("serve_profiles", frozenset({"pydantic"})),
    "pr-events": ("pr_events", frozenset()),
}
#: distribution -> {extra: the packages it may import inside a function only, and declares there}
EXTRAS: dict[str, dict[str, frozenset[str]]] = {
    "primitives-kit": {},
    "honesty-stats": {"arch": frozenset({"arch"})},
    "serve-profiles": {},
    "pr-events": {},
}


def _names(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Import):
        return {alias.name.split(".")[0] for alias in node.names}
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return {node.module.split(".")[0]}
    return set()


def _imports(path: pathlib.Path) -> tuple[set[str], set[str]]:
    """(imports outside any function, imports inside one) of the file's absolute imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    inner = {
        id(node)
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for node in ast.walk(fn)
    }
    module_level: set[str] = set()
    function_level: set[str] = set()
    for node in ast.walk(tree):
        (function_level if id(node) in inner else module_level).update(_names(node))
    return module_level, function_level


def _top_level_imports(path: pathlib.Path) -> set[str]:
    module_level, function_level = _imports(path)
    return module_level | function_level


@pytest.mark.parametrize("dist", sorted(FLOOR))
def test_every_import_is_stdlib_the_declared_set_or_the_package(dist: str) -> None:
    module, third_party = FLOOR[dist]
    root = pathlib.Path(importlib.import_module(module).__file__ or "").parent
    files = sorted(root.rglob("*.py"))
    assert files, f"no source found under {root}"
    allowed = set(sys.stdlib_module_names) | third_party | {module, "__future__"}
    lazy = set().union(*EXTRAS[dist].values())
    offenders: set[str] = set()
    for p in files:
        module_level, function_level = _imports(p)
        offenders |= {f"{p.relative_to(root)}: {name}" for name in module_level if name not in allowed}
        offenders |= {f"{p.relative_to(root)}: {name}" for name in function_level if name not in allowed | lazy}
    where = f"stdlib + {sorted(third_party)} (+ {sorted(lazy)} inside a function)"
    assert not offenders, f"{dist} imports outside {where}: {sorted(offenders)}"


def _requirement_name(req: str) -> str:
    return re.split(r"[\s;<>=!~\[]", req, maxsplit=1)[0]


@pytest.mark.parametrize("dist", sorted(FLOOR))
def test_the_distribution_declares_its_set_and_nothing_else(dist: str) -> None:
    reqs = requires(dist) or []
    core = {_requirement_name(r) for r in reqs if "extra ==" not in r}
    assert core == FLOOR[dist][1], core
    for extra, packages in EXTRAS[dist].items():
        declared = {_requirement_name(r) for r in reqs if re.search(rf"extra == ['\"]{extra}['\"]", r)}
        assert declared == packages, (extra, declared)
    extras = {m.group(1) for r in reqs if (m := re.search(r"extra == ['\"]([^'\"]+)['\"]", r))}
    assert extras == set(EXTRAS[dist]), extras


def test_the_checker_sees_a_forbidden_import(tmp_path: pathlib.Path) -> None:
    """The guard can fire: absolute imports are reported, a relative one is the package's own."""
    bad = tmp_path / "bad.py"
    bad.write_text("import sklearn\nfrom sqlalchemy import text\nfrom . import sibling\n", encoding="utf-8")
    assert _top_level_imports(bad) == {"sklearn", "sqlalchemy"}


def test_the_checker_tells_a_function_scoped_import_from_a_module_level_one(tmp_path: pathlib.Path) -> None:
    """An extra imported at module level (even under TYPE_CHECKING) is module-level; inside a def it is lazy."""
    src = tmp_path / "mixed.py"
    src.write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import arch\n"
        "def f():\n    from arch.bootstrap import MCS\n    return MCS\n",
        encoding="utf-8",
    )
    assert _imports(src) == ({"typing", "arch"}, {"arch"})
    lazy_only = tmp_path / "lazy.py"
    lazy_only.write_text("def f():\n    import arch\n    return arch\n", encoding="utf-8")
    assert _imports(lazy_only) == (set(), {"arch"})
