"""Where the content core reports what it learned WHILE running: a swallowed failure, a count.

The core runs inside the host's units of work (a request, a queued job), and the unit's record is
the host's. The core cannot import that, so it reports here and the host INSTALLS the sink that
lands it on the unit:

    degraded(reason)  the unit CONTINUED past a failure it swallowed (a skipped email, a doc the
                      embedder refused): the row must say "finished, and ate N errors", not "finished"
    note(**attrs)     a fact for the row (counts, skipped ids)

Both return whether anything was recorded. NO SINK = a no-op returning False, which is exactly
what a host's own `degraded()` does outside any unit: there is no row to mark. That default
cannot hide a degraded run when the host installs the sink in the module that OPENS units: a unit
then cannot exist before its sink does.

Stdlib only: a seam, like ports.py.
"""

from __future__ import annotations

from typing import Any, Protocol


class WorkSink(Protocol):
    def degraded(self, reason: str) -> bool:
        """Mark the current unit degraded; False when there is no current unit."""
        ...

    def note(self, **attrs: Any) -> bool:
        """Attach `attrs` to the current unit; False when there is no current unit."""
        ...


_SINK: WorkSink | None = None


def install(sink: WorkSink | None) -> WorkSink | None:
    """Install the host's sink (None removes it); returns the previous one, for tests to restore."""
    global _SINK
    prev, _SINK = _SINK, sink
    return prev


def degraded(reason: str) -> bool:
    return _SINK.degraded(reason) if _SINK is not None else False


def note(**attrs: Any) -> bool:
    return _SINK.note(**attrs) if _SINK is not None else False


__all__ = ["WorkSink", "degraded", "install", "note"]
