from __future__ import annotations

import re
from importlib.metadata import requires, version
from pathlib import Path

import market_ports


def test_version_is_the_installed_distribution() -> None:
    assert market_ports.__version__ == version("market-ports")


def test_a_named_time_zone_ships_its_database_where_the_os_has_none() -> None:
    """Windows has no system tz database: a ``ZoneInfo("Area/City")`` in the library raised
    ``ZoneInfoNotFoundError`` at import on a core-only install unless ``tzdata`` is a dependency."""
    src = Path(market_ports.__file__).parent
    named = [f for f in src.rglob("*.py") if re.search(r"ZoneInfo\(\s*[\"']", f.read_text(encoding="utf-8"))]
    assert named, "no ZoneInfo key left in the library: drop this test and the tzdata dependency"
    reqs = [r.replace(" ", "") for r in requires("market-ports") or []]
    assert any(r.startswith("tzdata") and "sys_platform=='win32'" in r and "extra" not in r for r in reqs), reqs
