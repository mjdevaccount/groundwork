"""Every public module defines `__all__`, and every name in it resolves."""

from __future__ import annotations

import importlib
import pkgutil

import pytest

import market_ports

MODULES = ["market_ports"] + [
    m.name for m in pkgutil.walk_packages(market_ports.__path__, "market_ports.") if "._" not in m.name
]


@pytest.mark.parametrize("name", MODULES)
def test_all_resolves(name: str) -> None:
    mod = importlib.import_module(name)
    assert hasattr(mod, "__all__"), f"{name} has no __all__"
    missing = [n for n in mod.__all__ if not hasattr(mod, n)]
    assert missing == []
