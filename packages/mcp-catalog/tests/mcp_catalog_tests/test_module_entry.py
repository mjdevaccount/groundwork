"""`python -m mcp_catalog` and `python -m mcp_catalog.cli` run the command; neither exits 0 having done nothing."""

from __future__ import annotations

import runpy
import sys
import warnings

import pytest


@pytest.mark.parametrize("module", ["mcp_catalog", "mcp_catalog.cli"])
def test_running_the_module_runs_the_command(module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", [module, "check", "--root", "/nonexistent-mcp-catalog-root"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # runpy: the module is already imported
        with pytest.raises(SystemExit) as exc:
            runpy.run_module(module, run_name="__main__")
    assert exc.value.code == 2  # no mcp-catalog.toml there: could not look, never a silent 0
