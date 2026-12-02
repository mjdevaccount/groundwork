"""The log/trace join: the active trace on every log line, and one logging configuration.

`add_trace_context` is a structlog processor: every line through the chain gets `trace_id` and
`span_id` when a span is active, and is untouched otherwise. One entry in the chain covers every
line, including code written later by someone who never heard of tracing; a `trace_id=` argument at
call sites would be applied inconsistently and put an observability concern in domain signatures.
W3C `traceparent` stays the wire format: these are the ids already in the ambient context, not a
second identity system.

`configure()` sets structlog AND the standard library's root handler in one call. The root
handler's `ProcessorFormatter` runs the same chain over records from plain `logging.getLogger()`
calls (`foreign_pre_chain`), so a module that never imported structlog still emits JSON with its
trace id: structlog and stdlib stop being two log planes.

Only the OpenTelemetry API is imported here (never the SDK): with no provider configured its calls
are cheap no-ops returning an invalid span, which is what lets the processor stay installed
unconditionally, one chain whether tracing is on or off.
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from typing import Any

import structlog
from opentelemetry import trace

__all__ = ["add_trace_context", "configure", "current_span_id", "current_trace_id", "shared_processors"]

EventDict = MutableMapping[str, Any]

# Frames WITHOUT their locals. structlog's ready-made `dict_tracebacks` shows locals, which writes
# every local of every frame into the line: a function holding a DSN, a password or a key as a local
# then logs it on any exception passing through. The frame list is what finds the line.
_TRACEBACKS = structlog.processors.ExceptionRenderer(structlog.tracebacks.ExceptionDictTransformer(show_locals=False))


def add_trace_context(_logger: Any, _method_name: str, event_dict: EventDict) -> EventDict:
    """structlog processor: add `trace_id` (32 hex) and `span_id` (16 hex) when a span is active.

    The no-span path is a contextvar read and a boolean check. The widths are the W3C ones and the
    zero-padding is required: a store looks a trace up by its full id, so an unpadded id links nowhere.
    """
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return event_dict
    event_dict["trace_id"] = format(ctx.trace_id, "032x")
    event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def current_trace_id() -> str | None:
    """The active trace id as 32-char hex, or None when nothing is traced (never "" or zeros).

    The join key between spans and a row a unit of work writes. None is the honest answer outside
    a span: a sentinel would look like linkage in a join and resolve to nothing.
    """
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def current_span_id() -> str | None:
    """The active span id as 16-char hex, or None when nothing is traced."""
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.span_id, "016x") if ctx.is_valid else None


def _service_stamp(service_name: str) -> Any:
    def _add(_logger: Any, _method: str, event_dict: EventDict) -> EventDict:
        event_dict.setdefault("service", service_name)
        return event_dict

    return _add


def shared_processors(service_name: str) -> list[Any]:
    """The chain, in the one correct order (the renderer, added by `configure()`, goes last).

    Contextvars, level, an ISO UTC timestamp, `service` (so one query separates processes), the
    trace context, and structured exception frames (a raw `exc_info` tuple would be rendered by
    `repr` and the location lost).
    """
    return [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _service_stamp(service_name),
        add_trace_context,
        _TRACEBACKS,
    ]


def configure(service_name: str, *, level: str = "INFO") -> None:
    """Configure structlog and the stdlib root handler for this process: JSON lines on stderr.

    Call once, before anything logs. Repeatable: the root handlers are REPLACED, never appended,
    so a second call does not duplicate output. An unknown `level` is INFO.
    """
    lvl = getattr(logging, level.upper(), logging.INFO)
    if not isinstance(lvl, int):
        lvl = logging.INFO
    pre_chain = shared_processors(service_name)
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(lvl)
    structlog.configure(
        processors=[*pre_chain, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(lvl),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
