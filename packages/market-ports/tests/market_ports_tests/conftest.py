from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterator

import pytest
import stamina

from market_ports.credentials import HTTP_LOGGERS

T0 = dt.datetime(2030, 1, 2, 15, 0, 5, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def _no_backoff_sleeps() -> Iterator[None]:
    """Retries still happen (capped at 5 attempts), but stamina never sleeps between them."""
    with stamina.set_testing(True, attempts=5, cap=True):
        yield


@pytest.fixture
def clock() -> object:
    return lambda: T0


@pytest.fixture
def every_record() -> Iterator[list[logging.LogRecord]]:
    """Every log record, any logger, any level, for the length of a test (the leak tests read it)."""
    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    root = logging.getLogger()
    handler, level = Keep(level=logging.DEBUG), root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    loggers = [logging.getLogger(n) for n in HTTP_LOGGERS]
    saved = [(lg.level, lg.disabled, lg.propagate) for lg in loggers]
    for lg in loggers:
        # Another tool's `logging.config` call (the whole workspace suite runs in this process) may have
        # disabled them; a capture that cannot see httpx would pass the leak test blind.
        lg.setLevel(logging.DEBUG)
        lg.disabled, lg.propagate = False, True
    yield records
    for lg, (lvl, disabled, propagate) in zip(loggers, saved, strict=True):
        lg.setLevel(lvl)
        lg.disabled, lg.propagate = disabled, propagate
    root.removeHandler(handler)
    root.setLevel(level)
