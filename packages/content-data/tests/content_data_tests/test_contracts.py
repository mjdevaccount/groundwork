"""content-data's import contracts (the workspace `pyproject.toml`, ids `content*`), proven to FIRE.

The workspace lint job runs every contract over the real tree; this proves the other direction: a
guard only ever seen passing may be passing because it cannot see. Each planted import runs
import-linter, in a subprocess, over a scratch copy of the package's source holding the same
content contracts, with the scratch copy ahead of the installed package on the path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[2]
WORKSPACE = PKG.parents[1]
_RUN = "from importlinter.cli import lint_imports; raise SystemExit(lint_imports(no_cache=True))"


def _contracts() -> list[dict[str, object]]:
    """The workspace's content contracts, read from the root pyproject (never a copy)."""
    root = tomllib.loads((WORKSPACE / "pyproject.toml").read_text(encoding="utf-8"))
    found = [c for c in root["tool"]["importlinter"]["contracts"] if str(c["id"]).startswith("content")]
    assert {c["id"] for c in found} == {"content", "content-neutral", "content-core-is-light"}, found
    return found


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _planted(tmp: Path, rel: str, line: str) -> Path:
    tree = tmp / "tree"
    shutil.copytree(PKG / "src", tree / "src")
    lines = ["[tool.importlinter]", 'root_packages = ["content_data"]', "include_external_packages = true", ""]
    for c in _contracts():
        lines += ["[[tool.importlinter.contracts]]", *(f"{k} = {_toml_value(v)}" for k, v in c.items()), ""]
    (tree / "pyproject.toml").write_text("\n".join(lines), encoding="utf-8")
    if rel:
        p = tree / "src" / "content_data" / rel
        p.write_text(p.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")
    return tree


def _lint(tree: Path) -> subprocess.CompletedProcess[str]:
    # a wide terminal: the summary line check below needs each verdict on its contract's own line
    env = {**os.environ, "PYTHONPATH": str(tree / "src"), "COLUMNS": "200"}
    return subprocess.run(
        [sys.executable, "-c", _RUN], cwd=tree, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def test_the_package_keeps_every_content_contract(tmp_path: Path) -> None:
    res = _lint(_planted(tmp_path, "", ""))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "0 broken" in res.stdout


@pytest.mark.parametrize(
    ("rel", "line", "contract"),
    [
        ("registry/loader.py", "import market_ports  # noqa", "content_data imports no first-party library"),
        ("rag/vectors.py", "import numpy  # noqa", "content_data imports no market-data, numeric"),
        ("registry/model.py", "import sqlalchemy  # noqa", "content_data's registry, ports and hook import no extra"),
    ],
)
def test_a_planted_import_breaks_its_contract(tmp_path: Path, rel: str, line: str, contract: str) -> None:
    res = _lint(_planted(tmp_path, rel, line))
    assert res.returncode == 1, res.stdout + res.stderr
    # The summary prints every contract once with its verdict; THIS contract's line must say BROKEN.
    verdicts = [ln for ln in res.stdout.splitlines() if ln.startswith(contract) and ln.endswith(("KEPT", "BROKEN"))]
    assert len(verdicts) == 1 and verdicts[0].endswith("BROKEN"), res.stdout
