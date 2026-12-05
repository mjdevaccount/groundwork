"""`trace_engine`'s verdict kept and rendered: a refused SQLAlchemy instrumentor is one log line, and
statements never spanned look like a quiet database, so the verdict is a gauge a rule can read."""

from __future__ import annotations

from typing import TYPE_CHECKING

from platform_kit.otel import tracing

if TYPE_CHECKING:
    import pytest
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def test_must_fire_refused_is_zero_attached_is_one(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    assert tracing.statement_spans_attached() is None
    assert tracing.statement_span_lines("svc_statement_spans") == []

    monkeypatch.setattr(SQLAlchemyInstrumentor, "instrument", lambda self, **kw: None)
    assert tracing.trace_engine(object()) is False
    assert tracing.statement_spans_attached() is False
    assert tracing.statement_span_lines("svc_statement_spans") == [
        "# HELP svc_statement_spans 1 when the SQLAlchemy instrumentor attached statement spans to this"
        " process's engine, 0 when it refused (tracing on, statements dark).",
        "# TYPE svc_statement_spans gauge",
        "svc_statement_spans 0",
    ]

    monkeypatch.setattr(tracing, "_trace_engine", lambda engine, *, skip_dep_check: True)
    assert tracing.trace_engine(object()) is True
    assert tracing.statement_span_lines("svc_statement_spans")[-1] == "svc_statement_spans 1"


def test_unknown_when_tracing_never_started() -> None:
    assert tracing.trace_engine(object()) is False
    assert tracing.statement_spans_attached() is None
    assert tracing.statement_span_lines("svc_statement_spans") == []
