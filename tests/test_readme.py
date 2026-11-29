"""The root README's package table matches the packages on disk.

A version written into prose is true on the day it is written and goes stale on the next release
unless something reads it. This test reads it: every directory under `packages/` has exactly one
row in the README's table, and the row's version is that package's `pyproject.toml` version.
"""

from __future__ import annotations

import pathlib
import re
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: | [`name`](packages/name) | purpose | version | python | builds on |
ROW = re.compile(r"^\| \[`(?P<name>[a-z0-9-]+)`\]\(packages/(?P=name)\) \|[^|]*\| (?P<version>[^ |]+) \|", re.M)


def _rows() -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for m in ROW.finditer((ROOT / "README.md").read_text(encoding="utf-8")):
        rows.setdefault(m["name"], []).append(m["version"])
    return rows


def _packages() -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for pyproject in sorted(ROOT.glob("packages/*/pyproject.toml")):
        project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
        found[pyproject.parent.name] = (project["version"], project["requires-python"])
    return found


def test_every_package_has_one_row() -> None:
    rows, packages = _rows(), _packages()
    assert packages, "no packages/*/pyproject.toml found"
    assert sorted(rows) == sorted(packages)
    assert all(len(v) == 1 for v in rows.values()), rows


def test_row_version_is_the_pyproject_version() -> None:
    rows = _rows()
    for name, (version, _) in _packages().items():
        assert rows[name] == [version], f"README row for {name} says {rows[name]}, pyproject says {version}"


def test_row_python_is_the_requires_python_floor() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for name, (_, requires) in _packages().items():
        floor = requires.removeprefix(">=")
        row = next(line for line in text.splitlines() if line.startswith(f"| [`{name}`]"))
        assert f"| {floor}+ |" in row, f"README row for {name} does not say {floor}+ ({requires})"
