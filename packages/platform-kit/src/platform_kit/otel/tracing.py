"""The provider bootstrap: the one place a process configures tracing.

INSTRUMENTATION IS NOT A DEPENDENCY OF CORRECTNESS. Every entry point here is fail-open: if the
collector is unreachable, the endpoint is wrong, a package is missing or a version pair disagrees,
the process runs exactly as it would untraced, and the failure is one WARNING on this module's
logger. The exporter is a batch processor on a background thread, so nothing on a request path
ever waits on the collector; a full queue drops spans, never requests.

ABSENCE OF CONFIG IS THE OFF SWITCH. `OTEL_EXPORTER_OTLP_ENDPOINT` is the standard variable every
SDK reads; unset, `setup()` starts nothing and every helper below is a no-op. There is no second,
private flag.

A module, not `opentelemetry-instrument`: a process with several entry points keeps the decision in
one call; the instrumented set is an explicit list (the async driver under SQLAlchemy is left OFF,
or every statement is two spans); and `setup()` can be unit-tested.

`setup()` is idempotent: a second provider would orphan the first (the SDK keeps the original and
warns), so spans would vanish into a provider nothing exports from.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from platform_kit.otel.sampling import DEFAULT_CAP, BoundedTraceSampler, env_sampler

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from opentelemetry.sdk.trace import TracerProvider

log: logging.Logger = logging.getLogger(__name__)

#: The standard endpoint variable; its absence is the off switch.
ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"
#: The standard service-name variable; when set it wins over the name the caller passes.
SERVICE_NAME_ENV = "OTEL_SERVICE_NAME"
#: Probe and scrape paths: the highest-volume, lowest-information requests a service serves.
#: Matched as substrings by the FastAPI instrumentation. A route holding a connection open for an
#: unbounded time (server-sent events) belongs here too: one server span plus a child per frame
#: grows a trace without bound, and the store then drops the whole trace.
DEFAULT_EXCLUDED_URLS = "healthz,readyz,metrics,favicon.ico"
DEFAULT_TRACER_NAME = "platform_kit.otel"

__all__ = [
    "DEFAULT_EXCLUDED_URLS",
    "DEFAULT_TRACER_NAME",
    "ENDPOINT_ENV",
    "SERVICE_NAME_ENV",
    "enabled",
    "instrument_app",
    "private_provider",
    "record_failure",
    "setup",
    "started",
    "statement_span_lines",
    "statement_spans_attached",
    "trace_engine",
    "tracer",
    "unit_span",
]

_state: dict[str, Any] = {"started": False, "tracer_name": DEFAULT_TRACER_NAME, "statement_spans": None}


def enabled() -> bool:
    """True when an OTLP endpoint is configured (non-blank `OTEL_EXPORTER_OTLP_ENDPOINT`)."""
    return bool((os.environ.get(ENDPOINT_ENV) or "").strip())


def started() -> bool:
    """True once `setup()` has installed the provider in this process."""
    return bool(_state["started"])


def setup(
    service_name: str,
    *,
    version: str | None = None,
    attributes: Mapping[str, str] | None = None,
    cap: int = DEFAULT_CAP,
    tracer_name: str = DEFAULT_TRACER_NAME,
    exporter: Any = None,
) -> bool:
    """Install the global provider and the outbound-HTTP instrumentation. True when tracing is on.

    `attributes` are extra resource attributes (for example the build's commit). The sampler is the
    environment's, wrapped by a `BoundedTraceSampler(cap)`. `exporter` defaults to the OTLP gRPC span
    exporter, which reads its own endpoint variables; a test passes an in-memory one. `tracer_name`
    is the instrumentation scope `unit_span()` and `tracer()` use. Idempotent and fail-open.
    """
    if _state["started"]:
        return True
    if not enabled() and exporter is None:
        log.debug("tracing dormant: %s unset", ENDPOINT_ENV)
        return False
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        if exporter is None:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter()
        resource_attrs: dict[str, str] = {"service.name": os.environ.get(SERVICE_NAME_ENV) or service_name}
        if version:
            resource_attrs["service.version"] = version
        resource_attrs.update(attributes or {})
        provider = TracerProvider(
            resource=Resource.create(resource_attrs), sampler=BoundedTraceSampler(env_sampler(), cap)
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _instrument("httpx", _httpx)
        _state.update(started=True, tracer_name=tracer_name)
        log.info("tracing enabled: service=%s endpoint=%s", service_name, os.environ.get(ENDPOINT_ENV, ""))
        return True
    except Exception as exc:
        log.warning("tracing setup failed, continuing WITHOUT tracing: %s: %s", type(exc).__name__, exc)
        return False


def _httpx() -> None:
    # The outbound edge: explains "slow because the upstream was", and PROPAGATES `traceparent`
    # so a trace survives a service boundary instead of each side starting its own. A process
    # without httpx has no outbound edge to trace: nothing to attach, and not a failure.
    if importlib.util.find_spec("httpx") is None:
        log.debug("httpx is not installed; no outbound spans to attach")
        return
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()


def _instrument(label: str, fn: Callable[[], None]) -> None:
    """One instrumentor; its failure costs that library's spans, never another's."""
    try:
        fn()
    except Exception as exc:
        log.warning("instrumentation for %s failed, continuing: %s: %s", label, type(exc).__name__, exc)


def private_provider() -> TracerProvider:
    """A provider that is NEVER set global, for an OTel-native vendor SDK to own.

    Such an SDK (an LLM-trace client, say), handed no provider, attaches its span processor to the
    GLOBAL one `setup()` installs: every span this process emits is then offered to the vendor's
    exporter too, and the vendor's spans leak into this process's trace store. Hand it this
    instead. No sampler, resource or exporter is set: the vendor configures its own. Building one
    starts nothing and needs no endpoint.
    """
    from opentelemetry.sdk.trace import TracerProvider

    return TracerProvider()


def trace_engine(engine: object, *, skip_dep_check: bool = False) -> bool:
    """Attach STATEMENT spans to one SQLAlchemy engine (or `AsyncEngine`), explicitly. Fail-open.

    Not `SQLAlchemyInstrumentor().instrument()` with no engine: that patches the module ATTRIBUTE
    `create_async_engine`, and a caller that imported the function by name before it ran builds its
    engine through the unpatched original, so it gets connect spans (patched on the class) and no
    statement span at all: instrumentation that looks healthy and answers nothing. Passing the
    engine removes the import-order question.

    The instrumentor is a per-process singleton: this attaches to the FIRST engine. Calling it again
    re-wraps the factory until `RecursionError`; to trace two engines, pass both in one call.
    Bound parameters are never captured.

    True only when the instrumentor reports itself attached afterwards. It REFUSES, without raising,
    a SQLAlchemy outside the range its release supports (it logs one error on its own logger and
    instruments nothing), so "the call returned" is not "statements are traced": that refusal is a
    WARNING here and a False.

    `skip_dep_check=True` lifts that range check, for a caller that has PROVED its SQLAlchemy works
    with the installed instrumentor (the instrumentor's declared range trails what its code
    supports: a release declaring `< 2.1` attaches and emits statement spans on 2.1). The caller
    owns that proof, and the return value still reports what attached.
    """
    if not _state["started"]:
        return False
    attached = _trace_engine(engine, skip_dep_check=skip_dep_check)
    _state["statement_spans"] = attached
    return attached


def _trace_engine(engine: object, *, skip_dep_check: bool) -> bool:
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        target = getattr(engine, "sync_engine", engine)
        inst = SQLAlchemyInstrumentor()
        inst.instrument(engine=target, enable_commenter=False, skip_dep_check=skip_dep_check)
    except Exception as exc:
        log.warning("tracing: engine instrumentation failed (%s: %s); statements stay dark", type(exc).__name__, exc)
        return False
    if not inst.is_instrumented_by_opentelemetry:
        log.warning("tracing: the SQLAlchemy instrumentor refused this engine (version range?); statements stay dark")
        return False
    log.info("tracing: statement spans attached to engine %s", id(target))
    return True


def statement_spans_attached() -> bool | None:
    """What the last `trace_engine` call in this process reported: None until one ran with tracing
    started (unknown, never False), else whether statement spans attached."""
    value = _state.get("statement_spans")
    return None if value is None else bool(value)


def statement_span_lines(metric: str) -> list[str]:
    """`<metric> 1|0` as Prometheus text-exposition lines (no trailing newline): 1 when the
    instrumentor attached statement spans, 0 when it refused (tracing on, statements dark); EMPTY
    before `trace_engine` ran with tracing started. The refusal is otherwise one log line, and
    statements that are never spanned look exactly like a quiet database. The name is the caller's.
    """
    attached = statement_spans_attached()
    if attached is None:
        return []
    return [
        f"# HELP {metric} 1 when the SQLAlchemy instrumentor attached statement spans to this process's"
        " engine, 0 when it refused (tracing on, statements dark).",
        f"# TYPE {metric} gauge",
        f"{metric} {int(attached)}",
    ]


def instrument_app(app: object, *, excluded_urls: str = DEFAULT_EXCLUDED_URLS) -> None:
    """Attach FastAPI request spans (the server span, and inbound `traceparent`) to one app. Fail-open.

    Per app, not in `setup()`: the provider is process-wide and one process may build several apps.
    """
    if not _state["started"]:
        return
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls=excluded_urls)  # type: ignore[arg-type]
    except Exception as exc:
        log.warning("FastAPI instrumentation failed, continuing: %s: %s", type(exc).__name__, exc)


def tracer() -> trace.Tracer | None:
    """The tracer, or None when tracing is off: the one place that decides."""
    if not _state["started"]:
        return None
    return trace.get_tracer(str(_state["tracer_name"]))


@contextmanager
def unit_span(name: str, **attributes: object) -> Iterator[trace.Span | None]:
    """A ROOT-able span around one unit of work no request wraps (one job, one cycle; never a tick).

    Yields None when tracing is off, so call sites need no conditional. Attribute values that are
    not str/bool/int/float are passed as `str()`, and None is left out. An exception that ESCAPES
    the body is recorded by the SDK; code that catches its own must call `record_failure()`.
    """
    t = tracer()
    if t is None:
        yield None
        return
    attrs: dict[str, str | bool | int | float] = {
        k: (v if isinstance(v, str | bool | int | float) else str(v)) for k, v in attributes.items() if v is not None
    }
    with t.start_as_current_span(name, attributes=attrs) as span:
        yield span


def record_failure(error: BaseException | str, *, error_type: str | None = None) -> None:
    """Mark the CURRENT span failed: status Error, `error.type`, and the message as the description.

    The SDK marks only exceptions that escape a span; a worker that catches its own to write its
    bookkeeping closes every span UNSET, so a failed run is identical to a healthy one and an error
    rate built on spans reads 0% forever. An exception also gets an exception event. A negative
    business outcome (cancelled, gated, declined) is NOT a failure. No-op when nothing is traced.
    """
    if not _state["started"]:
        return
    span = trace.get_current_span()
    if not span.get_span_context().is_valid:
        return
    try:
        if isinstance(error, BaseException):
            span.record_exception(error)
            span.set_attribute("error.type", error_type or type(error).__name__)
        else:
            span.set_attribute("error.type", error_type or "error")
        span.set_status(Status(StatusCode.ERROR, str(error)))
    except Exception as exc:  # pragma: no cover - telemetry never breaks the work
        log.warning("record_failure failed, continuing: %s: %s", type(exc).__name__, exc)
