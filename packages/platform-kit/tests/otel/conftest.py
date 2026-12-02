from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from platform_kit.otel import tracing

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    """`setup()`'s latch is process-wide by design; every test starts and ends dormant."""
    saved = dict(tracing._state)
    tracing._state.update(started=False, tracer_name=tracing.DEFAULT_TRACER_NAME)
    yield
    tracing._state.clear()
    tracing._state.update(saved)


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """A live provider exporting synchronously into memory, installed past the SDK's set-once guard."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    prev = otel_trace._TRACER_PROVIDER
    otel_trace._TRACER_PROVIDER = provider
    tracing._state.update(started=True, tracer_name="test.scope")
    try:
        yield exporter
    finally:
        otel_trace._TRACER_PROVIDER = prev
        provider.shutdown()
