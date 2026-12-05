"""The two .env readers against docker compose: the kit's own lib-env.test.sh, run here.

The harness exits 2 when it could not look (no bash, jq or python3; no docker compose in CI). That
is a SKIP on a workstation and a FAILURE in CI (``CI`` set), never a pass.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS = Path(__file__).with_name("lib-env.test.sh")


def test_both_readers_answer_what_compose_answers() -> None:
    bash = shutil.which("bash")
    if bash is None:
        if os.environ.get("CI"):
            pytest.fail("no bash in CI: the .env readers were not tested")
        pytest.skip("no bash here")
    # the harness runs the readers with the HOST's python3, as a consumer does: never the test venv,
    # so the venv's own bin directory (which `uv run` puts first on PATH) leaves PATH too
    venv_bin = str(Path(sys.executable).parent) if sys.prefix != sys.base_prefix else None
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p and p != venv_bin)
    r = subprocess.run([bash, HARNESS.as_posix()], capture_output=True, text=True, check=False, timeout=600, env=env)
    if r.returncode == 2 and not os.environ.get("CI"):
        pytest.skip(f"the harness could not look here: {r.stdout.strip().splitlines()[-1:]}")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FAIL" not in r.stdout
