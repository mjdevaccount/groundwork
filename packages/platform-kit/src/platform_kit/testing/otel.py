"""Test seams for `platform_kit.otel`: capture spans in memory, or hold tracing off, then restore.

`setup()` latches once per process and the SDK refuses a second global provider, so a test that
wants spans cannot call it. `captured_spans()` installs an in-memory provider past the SDK's
set-once guard, marks tracing started, and puts both back on exit; `tracing_off()` marks it
dormant for the block. A consumer's tests use these instead of reaching into module state.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from platform_kit.otel import tracing

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["captured_spans", "tracing_off"]


@contextmanager
def captured_spans(tracer_name: str = tracing.DEFAULT_TRACER_NAME) -> Iterator[InMemorySpanExporter]:
    """A live provider exporting synchronously into the yielded exporter; tracing marked started."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    prev_provider = otel_trace._TRACER_PROVIDER
    saved = dict(tracing._state)
    otel_trace._TRACER_PROVIDER = provider
    tracing._state.update(started=True, tracer_name=tracer_name)
    try:
        yield exporter
    finally:
        otel_trace._TRACER_PROVIDER = prev_provider
        tracing._state.clear()
        tracing._state.update(saved)
        provider.shutdown()


@contextmanager
def tracing_off() -> Iterator[None]:
    """Tracing marked dormant for the block (every helper a no-op), restored on exit."""
    saved = dict(tracing._state)
    tracing._state["started"] = False
    try:
        yield
    finally:
        tracing._state.clear()
        tracing._state.update(saved)
