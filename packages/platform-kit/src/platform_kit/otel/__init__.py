"""OpenTelemetry for a service process, behind the `[otel]` extra.

Three modules, each importable on its own:

- `platform_kit.otel.tracing`: the provider bootstrap (`setup()`, idempotent and fail-open), the
  per-app and per-engine instrumentation, `unit_span()` for work no request wraps, and
  `record_failure()` for a span whose code catches its own exception.
- `platform_kit.otel.sampling`: `BoundedTraceSampler`, a per-trace child-span budget wrapped
  around the environment's sampler.
- `platform_kit.otel.logs`: the structlog processor that stamps the active trace onto every log
  line, the ambient `current_trace_id()` / `current_span_id()`, and one `configure()` for structlog
  and the standard library's root handler together.

This package imports nothing at import time, so `import platform_kit.otel` costs nothing.
"""
