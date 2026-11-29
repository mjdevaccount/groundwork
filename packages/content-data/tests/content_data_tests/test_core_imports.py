"""The core needs no extra: `pip install content-data` imports every core module and no extra's vendor.

Each module outside `NEEDS_AN_EXTRA` is imported in a fresh interpreter, which then reports every
extra-only vendor module it loaded; there must be none. The import contract `content-core-is-light`
sees direct imports only (it cannot tell module scope from a lazy import); this is the module-scope
rule. CI's core-only `test-lowest (content-data, 3.12)` leg runs this file with no extra installed.
"""

from __future__ import annotations

import json
import pkgutil
import subprocess
import sys

import content_data

#: Vendor modules only an extra installs (db, gmail, evals).
EXTRA_VENDORS = (
    "sqlalchemy",
    "dlt",
    "google.auth",
    "google.oauth2",
    "googleapiclient",
    "httplib2",
    "tenacity",
    "structlog",
    "pydantic_evals",
    "pydantic_ai",
)
#: Modules whose import needs an extra (none may be reached from the core).
NEEDS_AN_EXTRA = ("content_data.mail.sources", "content_data.repositories")


def _core_modules() -> list[str]:
    names = ["content_data"]
    for info in pkgutil.walk_packages(content_data.__path__, "content_data."):
        if not info.name.startswith(NEEDS_AN_EXTRA):
            names.append(info.name)
    return sorted(names)


def test_the_core_is_more_than_the_root() -> None:
    mods = _core_modules()
    assert "content_data.registry.kinds" in mods and "content_data.conformance" in mods, mods


def test_every_core_module_imports_without_an_extra_vendor() -> None:
    mods = _core_modules()
    code = (
        "import importlib, json, sys\n"
        f"for m in {mods!r}: importlib.import_module(m)\n"
        f"print(json.dumps(sorted(v for v in {list(EXTRA_VENDORS)!r} if v in sys.modules)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []
