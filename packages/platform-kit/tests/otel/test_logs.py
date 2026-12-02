from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import pytest
import structlog

from platform_kit.otel import logs, tracing

if TYPE_CHECKING:
    from collections.abc import Iterator

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers = handlers
    root.setLevel(level)
    structlog.reset_defaults()


def test_no_span_leaves_the_line_and_the_ids_alone() -> None:
    assert logs.add_trace_context(None, "info", {"event": "x"}) == {"event": "x"}
    assert logs.current_trace_id() is None
    assert logs.current_span_id() is None


def test_an_active_span_is_stamped_at_w3c_widths(spans: InMemorySpanExporter) -> None:
    with tracing.unit_span("job") as span:
        assert span is not None
        ctx = span.get_span_context()
        got = logs.add_trace_context(None, "info", {"event": "x"})
        assert got["trace_id"] == format(ctx.trace_id, "032x") == logs.current_trace_id()
        assert got["span_id"] == format(ctx.span_id, "016x") == logs.current_span_id()
        assert len(got["trace_id"]) == 32
        assert len(got["span_id"]) == 16


def test_configure_bridges_stdlib_records_into_traced_json(
    restore_logging: None, spans: InMemorySpanExporter, capsys: pytest.CaptureFixture[str]
) -> None:
    logs.configure("worker", level="debug")
    assert logging.getLogger().level == logging.DEBUG
    with tracing.unit_span("job"):
        logging.getLogger("plain.module").info("from stdlib")
        trace_id = logs.current_trace_id()
    line = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert line["event"] == "from stdlib"
    assert line["service"] == "worker"
    assert line["level"] == "info"
    assert line["trace_id"] == trace_id
    assert line["timestamp"].endswith("Z")


def test_configure_replaces_handlers_and_unknown_levels_are_info(restore_logging: None) -> None:
    logs.configure("a", level="nonsense")
    logs.configure("a", level="BASIC_FORMAT")  # a logging attribute that is not a level
    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert root.level == logging.INFO


def test_exceptions_render_frames_without_locals(restore_logging: None, capsys: pytest.CaptureFixture[str]) -> None:
    logs.configure("a")
    secret = "do-not-log-me"
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("x").exception("failed")
    assert secret  # a local the frame held
    out = capsys.readouterr().err
    line = json.loads(out.strip().splitlines()[-1])
    frames = line["exception"][0]["frames"]
    assert frames
    assert frames[-1]["name"] == "test_exceptions_render_frames_without_locals"
    assert "do-not-log-me" not in out


def test_the_service_stamp_does_not_override_a_caller_value() -> None:
    stamp = logs.shared_processors("svc")[3]
    assert stamp(None, "info", {"service": "own"}) == {"service": "own"}
    assert stamp(None, "info", {}) == {"service": "svc"}
