"""The core needs no extra: every module outside `adapters` imports and loads no fitting library.

Each core module is imported in a fresh interpreter, which then reports which fitting libraries it
loaded; there must be none. The import contract `learn-core-is-light` sees direct imports only (it
cannot tell module scope from a lazy import); this is the module-scope rule. CI's core-only
`test-lowest (learn-kit, 3.12)` leg runs the suite with no extra installed, so the adapter suites
skip there and this file is what that leg proves.
"""

from __future__ import annotations

import json
import pkgutil
import subprocess
import sys

import pytest

import learn_kit

#: Modules only an extra installs (sqlalchemy arrives with optuna and mlflow).
EXTRA_VENDORS = (
    "sklearn",
    "venn_abers",
    "river",
    "optuna",
    "optuna_dashboard",
    "sksurv",
    "mlflow",
    "alembic",
    "sqlalchemy",
    "pandas",
)

_PROBE = """
import importlib, json, sys
for name in sys.argv[2:]:
    importlib.import_module(name)
vendors = json.loads(sys.argv[1])
print(json.dumps(sorted(v for v in vendors if v in sys.modules)))
"""


def core_modules() -> list[str]:
    """Every learn_kit module but the adapters, by walking the installed package."""
    found = ["learn_kit"]
    for info in pkgutil.walk_packages(learn_kit.__path__, "learn_kit."):
        if not info.name.startswith("learn_kit.adapters."):
            found.append(info.name)
    return sorted(found)


def loaded_vendors(modules: list[str]) -> list[str]:
    """The extra-only vendors a fresh interpreter has loaded after importing `modules`."""
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, json.dumps(EXTRA_VENDORS), *modules],
        capture_output=True,
        text=True,
        check=True,
    )
    return list(json.loads(done.stdout))


def test_the_core_is_more_than_the_root() -> None:
    mods = core_modules()
    assert {"learn_kit.gate", "learn_kit.forecast.platt", "learn_kit.adapters"} <= set(mods), mods
    assert not [m for m in mods if m.startswith("learn_kit.adapters.")], mods


def test_every_core_module_imports_without_an_extra_vendor() -> None:
    assert loaded_vendors(core_modules()) == []


def test_the_probe_sees_a_vendor_load() -> None:
    """The guard can fire: a module that loads a vendor is reported."""
    pytest.importorskip("sqlalchemy")
    assert loaded_vendors(["sqlalchemy"]) == ["sqlalchemy"]
