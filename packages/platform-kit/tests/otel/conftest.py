from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from platform_kit.otel import tracing
from platform_kit.testing.otel import captured_spans

if TYPE_CHECKING:
    from collections.abc import Iterator

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    """`setup()`'s latch is process-wide by design; every test starts and ends dormant."""
    saved = dict(tracing._state)
    tracing._state.update(started=False, tracer_name=tracing.DEFAULT_TRACER_NAME, statement_spans=None)
    yield
    tracing._state.clear()
    tracing._state.update(saved)


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """A live provider exporting synchronously into memory (the library's own test seam)."""
    with captured_spans("test.scope") as exporter:
        yield exporter
