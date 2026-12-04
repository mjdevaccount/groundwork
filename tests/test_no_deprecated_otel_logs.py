"""The pytest filter that ignores opentelemetry's `_logs` deprecation (pyproject.toml) is for a
DEPENDENCY's import (FastAPI 0.165). It must not hide one of ours: no package source imports the
deprecated module; use `opentelemetry.logs`."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_DEPRECATED = re.compile(r"^\s*(from\s+opentelemetry\._logs\b|import\s+opentelemetry\._logs\b)", re.M)


def test_no_package_imports_the_deprecated_otel_logs_module() -> None:
    files = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "packages/*.py"], check=True, capture_output=True, text=True
    ).stdout.split()
    assert files, "git ls-files saw no package source: this test could not look"
    hits = [f for f in files if _DEPRECATED.search((ROOT / f).read_text(encoding="utf-8", errors="replace"))]
    assert hits == [], f"import opentelemetry.logs, not the deprecated _logs: {hits}"
    assert _DEPRECATED.search("from opentelemetry._logs import Logger")
