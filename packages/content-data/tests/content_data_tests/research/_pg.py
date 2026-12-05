"""A real Postgres for the research mirror's own tests -- a faked cursor proves the caller, never the SQL.

The workspace's one rule for real-database suites (platform-kit's `tests/pg.py`): the DSN comes from
`PLATFORM_KIT_TEST_PG`; unset, one throwaway `postgres:18` testcontainer is started for the run; no
Docker either -> SKIP locally. CI sets `PLATFORM_KIT_TEST_PG_REQUIRED=1` beside its postgres service,
which turns that skip into a FAILURE: a suite that silently skips its only real-database check is a
guard that cannot fire. The mirror owns a whole schema (`research`), so each test gets its own
DATABASE rather than a scratch schema.
"""

from __future__ import annotations

import atexit
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg import sql

ENV = "PLATFORM_KIT_TEST_PG"
REQUIRED = "PLATFORM_KIT_TEST_PG_REQUIRED"

_CONTAINER: dict[str, Any] = {}


def _server() -> str:
    raw = (os.environ.get(ENV) or "").strip()
    if raw:
        return raw
    if os.environ.get(REQUIRED) == "1":
        pytest.fail(f"{REQUIRED}=1 but ${ENV} is unset: the real-Postgres tests would not run")
    if "url" not in _CONTAINER:
        try:
            from testcontainers.community.postgres import PostgresContainer

            pg = PostgresContainer("postgres:18", driver=None).start()
            atexit.register(pg.stop)
            _CONTAINER["url"] = pg.get_connection_url()
        except Exception as exc:  # no Docker / no image: the skip below names it
            _CONTAINER["url"] = ""
            _CONTAINER["why"] = f"{type(exc).__name__}: {exc}"
    if not _CONTAINER["url"]:
        pytest.skip(f"${ENV} unset and no testcontainer ({_CONTAINER.get('why')})")
    url: str = _CONTAINER["url"]
    return url


@contextmanager
def scratch_database() -> Iterator[str]:
    """A DSN to a fresh, empty database, dropped on the way out."""
    server = _server()
    name = f"mirror_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield server.rsplit("/", 1)[0] + "/" + name
    finally:
        with psycopg.connect(server, autocommit=True) as c:
            c.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
