"""The core needs no extra: `pip install content-data` imports every core module and no extra's vendor.

Each module outside `NEEDS_AN_EXTRA` is imported in a fresh interpreter (platform-kit's
`testing.imports` probe), which then reports every extra-only vendor module it loaded; there must be
none. The import contract `content-core-is-light` sees direct imports only (it cannot tell module
scope from a lazy import); this is the module-scope rule. CI's core-only
`test-lowest (content-data, 3.12)` leg runs this file with no extra installed.
"""

from __future__ import annotations

import content_data
from platform_kit.testing.imports import loaded_vendors, walk_modules

#: Vendor modules only an extra installs (db, gmail, telegram, evals, research).
EXTRA_VENDORS = (
    "sqlalchemy",
    "dlt",
    "google.auth",
    "google.oauth2",
    "googleapiclient",
    "httplib2",
    "tenacity",
    "structlog",
    "telethon",
    "pydantic_evals",
    "pydantic_ai",
)
#: Modules whose import needs an extra (none may be reached from the core).
NEEDS_AN_EXTRA = ("content_data.mail.sources", "content_data.repositories", "content_data.research")


def test_the_core_is_more_than_the_root() -> None:
    mods = walk_modules(content_data, skip=NEEDS_AN_EXTRA)
    assert "content_data.registry.kinds" in mods and "content_data.conformance" in mods, mods
    assert not [m for m in mods if m.startswith(NEEDS_AN_EXTRA)], mods


def test_every_core_module_imports_without_an_extra_vendor() -> None:
    assert loaded_vendors(walk_modules(content_data, skip=NEEDS_AN_EXTRA), EXTRA_VENDORS) == []
