"""What importing a package's modules loads, measured in a FRESH interpreter (standard library only).

A package whose core must not need an extra proves it by importing every core module in a new
process and asking which extra-only vendors landed in `sys.modules`. In-process the answer is
poisoned by whatever the test session already imported, so the probe is a subprocess of the
running interpreter. `walk_modules` lists a package's modules from its installed location, skipping
whole subpackages that need an extra.

    mods = walk_modules(my_pkg, skip=("my_pkg.adapters",))
    assert loaded_vendors(mods, ("sqlalchemy", "httpx")) == []
"""

from __future__ import annotations

import json
import pkgutil
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import ModuleType

__all__ = ["loaded_vendors", "walk_modules"]

#: the child's whole program: the request arrives as JSON on stdin (never spliced into code), the
#: answer is the last stdout line, so a module that prints on import cannot corrupt it
_PROBE = (
    "import importlib, json, sys\n"
    "ask = json.load(sys.stdin)\n"
    "for name in ask['modules']:\n"
    "    importlib.import_module(name)\n"
    "print(json.dumps(sorted(set(ask['vendors']) & set(sys.modules))))\n"
)


def walk_modules(package: ModuleType, *, skip: Sequence[str] = ()) -> list[str]:
    """The package and every module under it, sorted, minus those starting with a `skip` prefix."""
    names = [package.__name__]
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        if not info.name.startswith(tuple(skip)):
            names.append(info.name)
    return sorted(names)


def loaded_vendors(modules: Sequence[str], vendors: Sequence[str], *, timeout: float = 120) -> list[str]:
    """Import `modules` in a fresh interpreter; the `vendors` (exact module names) it then holds,
    sorted. An import that fails raises `subprocess.CalledProcessError` (its stderr attached)."""
    ask = json.dumps({"modules": list(modules), "vendors": list(vendors)})
    child = subprocess.run(
        [sys.executable, "-c", _PROBE], input=ask, capture_output=True, text=True, check=True, timeout=timeout
    )
    found: list[str] = json.loads(child.stdout.strip().splitlines()[-1])
    return found
