"""A per-trace span budget: no trace grows past `cap` child spans, whatever produced it.

A trace store enforces a per-trace size ceiling and drops the WHOLE trace past it. One long unit
of work (a nightly job over many rows, a backfill, a replay) under one root span can carry
hundreds of thousands of statement spans, so the unit that mattered most is the one left with no
trace at all, and every metric derived from spans silently leaves it out.

The bound lives in the sampler, not at each source: after `cap` child spans in one trace, further
children are DROPPED (not recorded, not exported) and one warning names the trace and the span
that tripped it. Root spans are never dropped, so the unit still exists with its duration and
outcome; what is lost is the tail of its detail, which the store would have discarded anyway.
This way the first `cap` spans survive instead of none.

The inner sampler is the one the SDK builds from `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG`
(default `parentbased_always_on`): the wrapper only ever turns a RECORD decision into a DROP,
never the reverse.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import sampling

if TYPE_CHECKING:
    from collections.abc import Sequence

log: logging.Logger = logging.getLogger(__name__)

#: The default budget. A statement span is about 1 KB and a common per-trace ceiling is 5 MB.
DEFAULT_CAP = 2000
#: Traces remembered at once; the tracking state is cleared wholesale past this, never grows.
MAX_TRACKED = 4096

__all__ = ["DEFAULT_CAP", "MAX_TRACKED", "BoundedTraceSampler", "env_sampler", "span_cap"]


def env_sampler() -> sampling.Sampler:
    """The sampler the SDK would build from the environment, or `parentbased_always_on`.

    A malformed variable must not cost tracing entirely: it is logged and the default is used.
    """
    getter = getattr(sampling, "_get_from_env_or_default", None)
    if callable(getter):
        try:
            got = getter()
        except Exception as exc:
            log.warning(
                "trace sampler from the environment is unreadable (%s: %s); using parentbased_always_on",
                type(exc).__name__,
                exc,
            )
        else:
            if isinstance(got, sampling.Sampler):
                return got
    return sampling.ParentBased(sampling.ALWAYS_ON)


def span_cap(raw: str | None, *, default: int = DEFAULT_CAP) -> int:
    """Parse a cap the caller read from its own setting: blank or None is `default`, below 1 is 1.

    A value that is not an integer is logged and `default` is used, never raised.
    """
    text = (raw or "").strip()
    if not text:
        return default
    try:
        return max(1, int(text))
    except ValueError:
        log.warning("trace span cap %r is not an integer; using %d", text, default)
        return default


class BoundedTraceSampler(sampling.Sampler):
    """Wraps `inner`; drops child spans past `cap` per trace. Root spans always defer to `inner`."""

    def __init__(self, inner: sampling.Sampler, cap: int = DEFAULT_CAP) -> None:
        self._inner = inner
        self._cap = max(1, cap)
        self._counts: dict[int, int] = {}
        self._capped: set[int] = set()

    @property
    def cap(self) -> int:
        """The child-span budget per trace."""
        return self._cap

    def should_sample(  # noqa: PLR0917 - the SDK sampler signature
        self,
        parent_context: Any,
        trace_id: int,
        name: str,
        kind: Any = None,
        attributes: Any = None,
        links: Sequence[Any] | None = None,
        trace_state: Any = None,
    ) -> sampling.SamplingResult:
        """The inner decision, turned into DROP for a child past the budget."""
        result = self._inner.should_sample(parent_context, trace_id, name, kind, attributes, links, trace_state)
        if result.decision != sampling.Decision.RECORD_AND_SAMPLE:
            return result
        parent = otel_trace.get_current_span(parent_context).get_span_context()
        if not parent.is_valid:
            # A new root: a fresh budget, and the only place the tracking state is pruned.
            if len(self._counts) >= MAX_TRACKED:
                self._counts.clear()
                self._capped.clear()
            self._counts[trace_id] = 0
            return result
        n = self._counts.get(trace_id, 0) + 1
        self._counts[trace_id] = n
        if n <= self._cap:
            return result
        if trace_id not in self._capped:
            self._capped.add(trace_id)
            log.warning(
                "trace_capped: trace %032x passed %d child spans at %r; further children dropped",
                trace_id,
                self._cap,
                name,
            )
        return sampling.SamplingResult(sampling.Decision.DROP, attributes=None, trace_state=result.trace_state)

    def get_description(self) -> str:
        """`BoundedTrace{cap=N,inner=...}`."""
        return f"BoundedTrace{{cap={self._cap},inner={self._inner.get_description()}}}"
