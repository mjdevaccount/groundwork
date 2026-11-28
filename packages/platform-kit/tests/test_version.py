"""`__version__` resolves lazily: a source checkout on `PYTHONPATH` with no installed distribution
imports (a shell library runs `python3 -S -P -m platform_kit.notify.cli shell` from a box
checkout), and an installed package still reports its real metadata version."""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

import platform_kit

from .notify.files import POLICY

#: The source tree, never `platform_kit.__file__`: a non-editable install (CI test-lowest) puts that in
#: site-packages, beside the dist-info this test must not see.
SRC = Path(__file__).resolve().parents[1] / "src"


def test_installed_package_reports_its_metadata_version():
    assert platform_kit.__version__ == version("platform-kit")
    assert platform_kit.__version__ != platform_kit.UNINSTALLED


def test_missing_metadata_reads_the_uninstalled_marker(monkeypatch):
    def _absent(_name: str) -> str:
        raise PackageNotFoundError("platform-kit")

    monkeypatch.setattr(platform_kit, "version", _absent)
    assert platform_kit.__version__ == platform_kit.UNINSTALLED


def test_an_unknown_attribute_still_raises():
    with pytest.raises(AttributeError, match="no_such_name"):
        _ = platform_kit.no_such_name


def _bare(*args: str) -> subprocess.CompletedProcess[str]:
    """Run under `-S -P` with only the source dir on the path: no site-packages, no dist-info."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PLATFORM_KIT"))}
    env["PYTHONPATH"] = str(SRC)
    return subprocess.run(
        [sys.executable, "-S", "-P", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_a_bare_source_checkout_imports_and_reports_uninstalled():
    run = _bare("-c", "import platform_kit; print(platform_kit.__version__)")
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == platform_kit.UNINSTALLED


def test_the_notify_shell_runs_from_a_bare_source_checkout():
    run = _bare("-m", "platform_kit.notify.cli", "shell", str(POLICY))
    assert run.returncode == 0, run.stderr
    assert any(line.startswith("_ENP_") for line in run.stdout.splitlines())
