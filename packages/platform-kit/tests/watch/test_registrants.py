"""Registrant discovery: the module that calls the registry is found from SOURCE, only those are
imported, and finding none is loud."""

from __future__ import annotations

import re
import sys
from typing import TYPE_CHECKING

import pytest

from platform_kit.watch.registrants import NoRegistrantsError, discover, load

if TYPE_CHECKING:
    from pathlib import Path

MARKER = re.compile(r"checks\.register\(")


def _pkg(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "rgx_app"
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    (root / "__init__.py").write_text("", encoding="utf-8")
    return root


def test_must_fire_a_new_registering_module_is_found_without_a_hand_list(tmp_path: Path) -> None:
    root = _pkg(
        tmp_path,
        {
            "a.py": "checks.register('a')\n",
            "deep/__init__.py": "",
            "deep/b.py": "x = 1\nchecks.register('b')\n",
            "plain.py": "x = 1\n",
            "runner.py": "checks.register('self')\n",
            "__pycache__/a.py": "checks.register('cached')\n",
        },
    )
    got = discover(root, "rgx_app", MARKER, skip={"runner"})
    assert got == ("rgx_app.a", "rgx_app.deep.b")


def test_finding_none_raises_unless_not_required(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"plain.py": "x = 1\n"})
    with pytest.raises(NoRegistrantsError, match="empty registry"):
        discover(root, "rgx_app", MARKER)
    assert discover(root, "rgx_app", MARKER, required=False) == ()


def test_load_imports_each_and_an_import_error_propagates(tmp_path: Path) -> None:
    root = _pkg(tmp_path, {"ok.py": "LOADED = True\n", "bad.py": "raise RuntimeError('broken registrant')\n"})
    sys.path.insert(0, str(tmp_path))
    try:
        assert load(["rgx_app.ok"]) == ("rgx_app.ok",)
        assert sys.modules["rgx_app.ok"].LOADED is True
        with pytest.raises(RuntimeError, match="broken registrant"):
            load(["rgx_app.bad"])
    finally:
        sys.path.remove(str(tmp_path))
        for m in [m for m in sys.modules if m == "rgx_app" or m.startswith("rgx_app.")]:
            del sys.modules[m]
    assert root.exists()
