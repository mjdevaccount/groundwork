"""The package says the version its distribution says (a consumer pins the TAG; the tag, pyproject and
`__version__` must be one number, or a skew report reads the wrong one)."""

from __future__ import annotations

import tomllib
from importlib import metadata
from pathlib import Path

import content_data


def test_one_version_everywhere() -> None:
    pyproject = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))
    assert content_data.__version__ == pyproject["project"]["version"] == metadata.version("content-data")
