"""The core needs no extra: `pip install market-ports` imports every core module and no extra's vendor.

Each module outside `NEEDS_AN_EXTRA` is imported in a fresh interpreter, which then reports every
extra-only vendor module it loaded; there must be none. CI's `test-lowest (market-ports, 3.12)` leg
runs this file in an environment with no extra installed.
"""

from __future__ import annotations

import json
import pkgutil
import subprocess
import sys

import market_ports

#: Vendor modules only an extra installs.
#: The adapters import theirs lazily, at fetch time, so they count as core modules here.
EXTRA_VENDORS = (
    "hishel",
    "websockets",
    "yfinance",
    "pandas",
    "numpy",
    "scipy",
    "curl_cffi",
    "openpyxl",
    "exchange_calendars",
    "financedatabase",
    "polars",
)
#: Modules whose import needs an extra (none may be reached from the core).
NEEDS_AN_EXTRA: tuple[str, ...] = ()


def _core_modules() -> list[str]:
    names = ["market_ports"]
    for info in pkgutil.walk_packages(market_ports.__path__, "market_ports."):
        if not info.name.startswith(NEEDS_AN_EXTRA):
            names.append(info.name)
    return sorted(names)


def test_every_core_module_imports_without_an_extra_vendor() -> None:
    mods = _core_modules()
    code = (
        "import importlib, json, sys\n"
        f"for m in {mods!r}: importlib.import_module(m)\n"
        f"print(json.dumps(sorted(v for v in {list(EXTRA_VENDORS)!r} if v in sys.modules)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []
