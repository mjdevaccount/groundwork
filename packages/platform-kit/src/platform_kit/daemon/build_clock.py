"""What an ON-DEMAND build cost, whether its last attempt failed, and whether one is hung (standard
library).

A build that runs when a caller asks (a cache refresh, a map rebuilt on a cold read) computes its
duration on every run and, without this, delivers it to nobody: its slowness is found by a person
with a stopwatch after something downstream went red. This is the landing spot a rule can read,
rendered as Prometheus text-exposition lines into the caller's own exposition.

Series, under the caller's `prefix` (`P`):

  P_seconds{phase}            the LAST finished build, by phase (`total` = wall clock)
  P_<extra>                   one gauge per declared extra reading of that build
  P_last_timestamp_seconds    unix time that build finished
  Ps_total{outcome}           ok | failed since the process started
  P_last_attempt_failed       1 when the most recent FINISHED attempt failed, else 0
  P_inflight_seconds          how long the OLDEST build in flight has been running; 0 when none is

`last_attempt_failed` is the one a rule reads. The counters cannot say it: builds happen on demand,
so "failures in a window with no success beside them" resolves by itself once callers stop asking,
and a fixed build looks like more of the same when the old process had built once. It is a STATE:
it holds until a build really succeeds, and a new process starts it clean.

`inflight_seconds` is the only place a HUNG build shows (it moves no counter and fails nothing), so
the clock is OWNED: `running()` is a block around one build, and only leaving that block removes
that build's entry. A module-level stamp any caller could clear lets a build cancelled while still
queued behind a hung one clear the hung one's.

ABSENT UNTIL A BUILD FINISHES, for the cost gauges and the outcome: a zero would say the build is
free; publishing nothing says nothing was built in this process, which is true. `inflight_seconds`
appears as soon as a build STARTS, so a process that never publishes it never started one.

    CLOCK = BuildClock("app_map_build", what="map build", phases=("total", "read"),
                       extras={"slowest_read_seconds": "The slowest single read of the last build."})
    with CLOCK.running():
        ...
        CLOCK.record({"total": 2.1, "read": 1.9}, slowest_read_seconds=0.7)
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

from platform_kit.daemon.gauges import exposition_line

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

__all__ = ["OUTCOMES", "BuildClock"]

OUTCOMES = ("ok", "failed")
_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


class BuildClock:
    """The cost, outcome and in-flight clock of one on-demand build, as exposition lines.

    Args:
        prefix: the metric prefix (`P` above); a lower-case Prometheus name.
        what: the build, in words, for the HELP lines ("map build").
        phases: the closed set of phase labels; `record` refuses any other. Rendered in this order.
        extras: further gauges of the last build, suffix -> HELP text; `record` requires exactly these.
    """

    def __init__(
        self, prefix: str, *, what: str, phases: Sequence[str], extras: Mapping[str, str] | None = None
    ) -> None:
        extras = dict(extras or {})
        for name in (prefix, *phases, *extras):
            if not _NAME.match(name):
                raise ValueError(f"BuildClock: {name!r} is not a lower-case metric name part")
        if not phases or len(set(phases)) != len(phases):
            raise ValueError(f"BuildClock: phases must be non-empty and distinct, got {list(phases)}")
        if not what.strip() or any(not str(h).strip() for h in extras.values()):
            raise ValueError("BuildClock: `what` and every extra's HELP text must be non-blank")
        self.prefix: str = prefix
        self.what: str = what
        self.phases: tuple[str, ...] = tuple(phases)
        self.extras: Mapping[str, str] = MappingProxyType(extras)
        self._lock = threading.Lock()
        self._running: dict[object, float] = {}
        self.reset()

    def reset(self) -> None:
        """Forget everything this process recorded (tests; a clock is otherwise process-lived)."""
        with self._lock:
            self._last: dict[str, float] = {}
            self._extra: dict[str, float] = {}
            self._last_ts: float | None = None
            self._counts: dict[str, int] = {}
            self._last_failed: bool | None = None
            self._running.clear()

    @contextlib.contextmanager
    def running(self) -> Iterator[None]:
        """The build inside this block is in flight from entry until the block is left by ANY road:
        a return, a raise, or a cancellation. The entry belongs to this block alone."""
        mine = object()
        with self._lock:
            self._running[mine] = time.monotonic()
        try:
            yield
        finally:
            with self._lock:
                del self._running[mine]

    def record(self, phase_s: Mapping[str, float], **extras: float) -> None:
        """A build FINISHED: call it last, once the result exists (a build that raises after this
        is counted as a success AND a failure). A phase outside `phases`, or extras other than the
        declared set, are refused loudly: a label nobody declared is a series nobody reads."""
        if unknown := set(phase_s) - set(self.phases):
            raise ValueError(f"{self.prefix}: phase {sorted(unknown)} not in {self.phases}")
        if set(extras) != set(self.extras):
            raise ValueError(f"{self.prefix}: extras {sorted(extras)} != declared {sorted(self.extras)}")
        with self._lock:
            self._last = {p: float(v) for p, v in phase_s.items()}
            self._extra = {k: float(v) for k, v in extras.items()}
            self._last_ts = time.time()
            self._counts["ok"] = self._counts.get("ok", 0) + 1
            self._last_failed = False

    def failed(self) -> None:
        """A build RAISED. The previous readings stay: they describe the last build that finished."""
        with self._lock:
            self._counts["failed"] = self._counts.get("failed", 0) + 1
            self._last_failed = True

    def render_lines(self) -> list[str]:
        """Exposition lines (no trailing newline); empty until a build has started."""
        with self._lock:
            return self._render()

    def _render(self) -> list[str]:
        p, what, out = self.prefix, self.what, []
        if self._running or self._counts:
            # nothing in flight IS zero seconds in flight: a measurement. Unknown is the series absent.
            oldest = max((time.monotonic() - since for since in self._running.values()), default=0.0)
            out += [
                f"# HELP {p}_inflight_seconds Seconds the {what} running NOW has been running;"
                " 0 when none is. A hung build shows only here.",
                f"# TYPE {p}_inflight_seconds gauge",
                exposition_line(f"{p}_inflight_seconds", {}, round(oldest, 3)),
            ]
        if self._last_failed is not None:
            out += [
                f"# HELP {p}_last_attempt_failed 1 when the most recent finished {what} failed"
                " (the previous result, if any, is still being served), else 0.",
                f"# TYPE {p}_last_attempt_failed gauge",
                exposition_line(f"{p}_last_attempt_failed", {}, 1.0 if self._last_failed else 0.0),
            ]
        if self._counts:
            out += [
                f"# HELP {p}s_total {what.capitalize()}s since the process started, by outcome. A failed"
                " build keeps the previous result in service, so this is where a failing build shows.",
                f"# TYPE {p}s_total counter",
            ]
            out += [exposition_line(f"{p}s_total", {"outcome": o}, float(self._counts.get(o, 0))) for o in OUTCOMES]
        if self._last_ts is None:
            return out
        out += [
            f"# HELP {p}_seconds Seconds the LAST finished {what} spent, by phase (total = wall clock)."
            " ABSENT = no build has finished in this process.",
            f"# TYPE {p}_seconds gauge",
        ]
        out += [
            exposition_line(f"{p}_seconds", {"phase": ph}, self._last[ph]) for ph in self.phases if ph in self._last
        ]
        for suffix, help_text in self.extras.items():
            out += [
                f"# HELP {p}_{suffix} {help_text}",
                f"# TYPE {p}_{suffix} gauge",
                exposition_line(f"{p}_{suffix}", {}, self._extra[suffix]),
            ]
        out += [
            f"# HELP {p}_last_timestamp_seconds Unix time the last {what} finished.",
            f"# TYPE {p}_last_timestamp_seconds gauge",
            exposition_line(f"{p}_last_timestamp_seconds", {}, self._last_ts),
        ]
        return out
