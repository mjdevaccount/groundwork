"""`platform_kit.testing.imports`: the fresh-interpreter import probe, proven both ways."""

from __future__ import annotations

import subprocess

import pytest

import platform_kit
from platform_kit.testing.imports import loaded_vendors, walk_modules


def test_walk_lists_the_package_and_skips_a_prefix() -> None:
    every = walk_modules(platform_kit)
    assert every[0] == "platform_kit" and every == sorted(every)
    assert "platform_kit.notify.ledger" in every and "platform_kit.testing.imports" in every
    kept = walk_modules(platform_kit, skip=("platform_kit.notify",))
    assert "platform_kit.notify.ledger" not in kept and "platform_kit.testing.imports" in kept


def test_a_stdlib_import_loads_no_vendor_and_a_vendor_import_is_seen() -> None:
    assert loaded_vendors(["json"], ["pytest"]) == []
    assert loaded_vendors(["pytest"], ["pytest", "no_such_vendor"]) == ["pytest"]


def test_an_import_that_fails_raises() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        loaded_vendors(["no_such_module_anywhere"], [])
