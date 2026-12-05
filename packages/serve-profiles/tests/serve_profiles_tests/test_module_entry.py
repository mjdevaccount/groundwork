"""``python -m serve_profiles`` runs the CLI; importing the module runs nothing."""

from __future__ import annotations

import importlib
import runpy
import sys

import pytest


def test_module_entry_runs_the_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["serve-profiles", "list"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("serve_profiles", run_name="__main__")
    assert exc.value.code == 0
    assert "16gb-blackwell" in capsys.readouterr().out


def test_importing_the_module_runs_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    importlib.import_module("serve_profiles.__main__")
    assert capsys.readouterr().out == ""
