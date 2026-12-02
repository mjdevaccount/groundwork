from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from platform_kit.otel import tracing

if TYPE_CHECKING:
    from collections.abc import Iterator

    from opentelemetry.sdk.trace import TracerProvider


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[TracerProvider]]:
    """Capture the provider `setup()` installs instead of setting the process-global one."""
    got: list[TracerProvider] = []
    monkeypatch.setattr(otel_trace, "set_tracer_provider", got.append)
    monkeypatch.setattr(tracing, "_httpx", lambda: None)
    yield got
    for p in got:
        p.shutdown()


def test_dormant_without_an_endpoint(monkeypatch: pytest.MonkeyPatch, installed: list[TracerProvider]) -> None:
    monkeypatch.delenv(tracing.ENDPOINT_ENV, raising=False)
    assert tracing.enabled() is False
    assert tracing.setup("svc") is False
    assert tracing.started() is False
    assert installed == []
    monkeypatch.setenv(tracing.ENDPOINT_ENV, "   ")
    assert tracing.setup("svc") is False


def test_setup_installs_a_bounded_provider_once(
    monkeypatch: pytest.MonkeyPatch, installed: list[TracerProvider]
) -> None:
    monkeypatch.setenv(tracing.ENDPOINT_ENV, "http://collector.invalid:4317")
    monkeypatch.delenv(tracing.SERVICE_NAME_ENV, raising=False)
    assert tracing.setup("svc", version="1.2.3", attributes={"service.instance.git_sha": "abc"}, cap=7) is True
    assert tracing.started() is True
    (provider,) = installed
    attrs = dict(provider.resource.attributes)
    assert attrs["service.name"] == "svc"
    assert attrs["service.version"] == "1.2.3"
    assert attrs["service.instance.git_sha"] == "abc"
    assert provider.sampler.get_description().startswith("BoundedTrace{cap=7,")
    assert tracing.setup("other") is True  # idempotent: no second provider
    assert len(installed) == 1


def test_service_name_env_wins_and_version_is_optional(
    monkeypatch: pytest.MonkeyPatch, installed: list[TracerProvider]
) -> None:
    monkeypatch.setenv(tracing.SERVICE_NAME_ENV, "from-env")
    assert tracing.setup("svc", exporter=InMemorySpanExporter(), tracer_name="my.scope") is True
    attrs = dict(installed[0].resource.attributes)
    assert attrs["service.name"] == "from-env"
    assert "service.version" not in attrs
    assert tracing.tracer() is not None
    assert tracing._state["tracer_name"] == "my.scope"


def test_setup_failure_is_a_warning_never_a_raise(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(_p: object) -> None:
        raise RuntimeError("provider refused")

    monkeypatch.setattr(otel_trace, "set_tracer_provider", boom)
    assert tracing.setup("svc", exporter=InMemorySpanExporter()) is False
    assert tracing.started() is False
    assert "continuing WITHOUT tracing" in caplog.text


def test_one_instrumentor_failing_costs_only_its_own_spans(
    monkeypatch: pytest.MonkeyPatch, installed: list[TracerProvider], caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> None:
        raise ImportError("no httpx instrumentation")

    monkeypatch.setattr(tracing, "_httpx", boom)
    assert tracing.setup("svc", exporter=InMemorySpanExporter()) is True
    assert "instrumentation for httpx failed" in caplog.text


def test_httpx_instrumentation_attaches_and_detaches() -> None:
    pytest.importorskip("httpx")
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    tracing._httpx()
    try:
        assert HTTPXClientInstrumentor().is_instrumented_by_opentelemetry
    finally:
        HTTPXClientInstrumentor().uninstrument()


def test_helpers_are_no_ops_while_dormant() -> None:
    assert tracing.tracer() is None
    with tracing.unit_span("job", x=1) as span:
        assert span is None
    tracing.record_failure(ValueError("x"))
    assert tracing.trace_engine(object()) is False
    tracing.instrument_app(object())


def test_unit_span_coerces_attributes_and_drops_none(spans: InMemorySpanExporter) -> None:
    with tracing.unit_span("job.run", kind="nightly", n=3, ok=True, ratio=0.5, obj=[1], gone=None) as span:
        assert span is not None
    (got,) = spans.get_finished_spans()
    assert got.name == "job.run"
    assert dict(got.attributes or {}) == {"kind": "nightly", "n": 3, "ok": True, "ratio": 0.5, "obj": "[1]"}
    assert got.instrumentation_scope is not None
    assert got.instrumentation_scope.name == "test.scope"


def test_record_failure_marks_the_current_span(spans: InMemorySpanExporter) -> None:
    with tracing.unit_span("a"):
        tracing.record_failure(KeyError("missing"))
    with tracing.unit_span("b"):
        tracing.record_failure(KeyError("missing"), error_type="lookup")
    with tracing.unit_span("c"):
        tracing.record_failure("upstream said no")
    with tracing.unit_span("d"):
        tracing.record_failure("timeout", error_type="deadline")
    a, b, c, d = spans.get_finished_spans()
    assert all(s.status.status_code is StatusCode.ERROR for s in (a, b, c, d))
    assert [dict(s.attributes or {})["error.type"] for s in (a, b, c, d)] == ["KeyError", "lookup", "error", "deadline"]
    assert [e.name for e in a.events] == ["exception"]
    assert c.events == () or list(c.events) == []
    assert c.status.description == "upstream said no"


def test_record_failure_outside_any_span_does_nothing(spans: InMemorySpanExporter) -> None:
    tracing.record_failure(ValueError("x"))
    assert spans.get_finished_spans() == ()


def test_trace_engine_attaches_statement_spans(spans: InMemorySpanExporter) -> None:
    """On the installed SQLAlchemy, with the instrumentor's declared range lifted: real SELECT spans.

    The lock here carries a SQLAlchemy newer than the instrumentor release declares, so this is the
    proof `skip_dep_check` rests on, not a mock of it."""
    import sqlalchemy as sa
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    engine = sa.create_engine("sqlite://")
    try:
        assert tracing.trace_engine(engine, skip_dep_check=True) is True
        with engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))
        assert any(s.name.startswith("SELECT") for s in spans.get_finished_spans())
    finally:
        SQLAlchemyInstrumentor().uninstrument()
        engine.dispose()


def test_trace_engine_refused_by_the_instrumentor_is_false_and_warned(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    monkeypatch.setattr(SQLAlchemyInstrumentor, "instrument", lambda self, **kw: None)  # returns, attaches nothing
    assert tracing.trace_engine(object()) is False
    assert "refused this engine" in caplog.text


def test_skip_dep_check_reaches_the_instrumentor_only_when_asked(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    seen: list[object] = []
    monkeypatch.setattr(SQLAlchemyInstrumentor, "instrument", lambda self, **kw: seen.append(kw["skip_dep_check"]))
    tracing.trace_engine(object())
    tracing.trace_engine(object(), skip_dep_check=True)
    assert seen == [False, True]


def test_trace_engine_failure_is_a_warning(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    def boom(self: Any, **kw: Any) -> None:
        raise RuntimeError("cannot attach")

    monkeypatch.setattr(SQLAlchemyInstrumentor, "instrument", boom)
    assert tracing.trace_engine(object()) is False
    assert "statements stay dark" in caplog.text


def test_instrument_app_attaches_and_failure_is_a_warning(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from fastapi import FastAPI
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    app = FastAPI()
    tracing.instrument_app(app, excluded_urls="healthz")
    try:
        assert getattr(app, "_is_instrumented_by_opentelemetry", False) is True
    finally:
        FastAPIInstrumentor.uninstrument_app(app)

    def boom(*a: Any, **kw: Any) -> None:
        raise RuntimeError("cannot attach")

    monkeypatch.setattr(FastAPIInstrumentor, "instrument_app", boom)
    tracing.instrument_app(FastAPI())
    assert "FastAPI instrumentation failed" in caplog.text


def test_the_test_seams_restore_what_they_found() -> None:
    from platform_kit.testing.otel import captured_spans, tracing_off

    assert tracing.started() is False
    with captured_spans("seam") as exporter:
        assert tracing.started() is True
        with tracing_off():
            assert tracing.tracer() is None
        assert tracing.started() is True
        with tracing.unit_span("u"):
            pass
    assert [s.name for s in exporter.get_finished_spans()] == ["u"]
    assert tracing.started() is False


def test_httpx_absent_attaches_nothing_and_logs_no_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "httpx" else real(name, *a))
    with caplog.at_level(logging.DEBUG):
        tracing._httpx()
    assert "httpx is not installed" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_private_provider_is_never_the_global_one(spans: InMemorySpanExporter) -> None:
    from opentelemetry.sdk.trace import TracerProvider

    before = otel_trace.get_tracer_provider()
    mine = tracing.private_provider()
    assert isinstance(mine, TracerProvider)
    assert mine is not before and mine is not tracing.private_provider()
    assert otel_trace.get_tracer_provider() is before
    with mine.get_tracer("vendor").start_as_current_span("vendor-span"):
        pass
    assert spans.get_finished_spans() == (), "a vendor span reached the process's exporter"
    mine.shutdown()
