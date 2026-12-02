"""Gauge and counter readings for a store many processes write: the value types and the counter math.

A worker process publishes its readings into one shared row store (one row per daemon, name and
label set) that an exposition renders. Two kinds of reading go in, and they must not be mixed:

  Gauge     a point-in-time value, SET over the row.
  Total     a counter (the name ends `_total`): this process's RUNNING TOTAL since it started.

A counter row is one counter summed over every process that ever wrote it, so the store ADDS to it,
never sets it. Setting would lose a restart: the first count after it writes 1 over a stored 1, and
a reader's `increase()` sees neither a rise nor a reset (a reset is only visible as a drop).
`Increments` turns each process's running total into the increment its next write adds, the rule
prometheus_client's multiprocess mode follows (a dead process's counts stay in the sum) without its
shared directory, which cannot span hosts or containers.

  Gauge / Total      the value types; a `_total` name refused as a Gauge, any other refused as a Total
  is_counter         the one test of which kind a name is
  shape_error        why a (daemon, name, labels) could not be rendered, or None
  split_renderable   the renderable readings and a reason for each other one
  series_key         the row's key: (daemon, name, labels as sorted JSON)
  LabelCounter       a counter per (role, label value) over a CLOSED value set
  Increments         running total -> increment, reserved before a write and given back if it fails

Standard library only. The store, its SQL and its driver are the caller's.
"""

from __future__ import annotations

import dataclasses
import json
import re
import threading
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "COUNTER_SUFFIX",
    "LABEL_RE",
    "NAME_RE",
    "Gauge",
    "Increments",
    "LabelCounter",
    "SeriesKey",
    "Total",
    "is_counter",
    "series_key",
    "shape_error",
    "split_renderable",
]

#: The Prometheus (OpenMetrics) counter suffix. A series named so is cumulative and monotone.
COUNTER_SUFFIX: Final = "_total"

#: A metric name the exposition can render.
NAME_RE: Final = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
#: A label key (and the daemon name, which renders as the `daemon` label).
LABEL_RE: Final = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

#: (daemon, name, labels as sorted JSON): one series, as Prometheus treats `{a,b}` and `{b,a}` as one.
SeriesKey = tuple[str, str, str]


def is_counter(name: str) -> bool:
    """True for a counter series: its row is added to, and it renders `# TYPE counter`."""
    return name.endswith(COUNTER_SUFFIX)


@dataclass(frozen=True)
class Gauge:
    """One point-in-time reading. `labels` is the label set (None or {} for none), part of the key.

    `value` None = observed with no value (renders NaN), never coerced to 0. A name ending `_total`
    is refused: that row is added to, so a point-in-time value under it would grow without bound.
    """

    name: str
    value: float | None
    labels: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if is_counter(self.name) and not isinstance(self, Total):
            raise ValueError(
                f"{self.name} ends {COUNTER_SUFFIX!r}, so its row is ADDED to: a running total since "
                "this process started is a `Total` (a LabelCounter makes one); a point-in-time value "
                "needs a name that does not end so"
            )


@dataclass(frozen=True)
class Total(Gauge):
    """A counter reading: this process's RUNNING TOTAL since it started, never a point-in-time value.

    `Increments.reserve` turns it into the increment the row is added by. `value` None marks a
    series key only (a retirement), never a count.
    """

    def __post_init__(self) -> None:
        if not is_counter(self.name):
            raise ValueError(f"a Total is a counter: {self.name} must end {COUNTER_SUFFIX!r}")


def shape_error(daemon: object, name: object, labels: object) -> str | None:
    """Why this row could not be rendered, or None. A row that fails here would be skipped by every
    scrape and never shown, so a writer refuses it and a prune deletes it, by this one rule."""
    if not isinstance(labels, dict):
        return f"bad metric row {daemon}/{name}"
    if not NAME_RE.match(str(name)) or not LABEL_RE.match(str(daemon)):
        return f"bad metric row {daemon}/{name}"
    if any(not LABEL_RE.match(str(k)) for k in labels) or "daemon" in labels:
        return f"bad labels on {name}: {sorted(map(str, labels))}"
    return None


def split_renderable(daemon: str, gauges: Iterable[Gauge]) -> tuple[list[Gauge], list[str]]:
    """-> (the readings the exposition can render, why each other one cannot). One bad series must
    not cost a daemon every other reading, so a writer lands the first list and reports the second."""
    good: list[Gauge] = []
    refused: list[str] = []
    for g in gauges:
        why = shape_error(daemon, g.name, g.labels or {})
        if why is None:
            good.append(g)
        else:
            refused.append(why)
    return good, refused


def series_key(daemon: str, g: Gauge) -> SeriesKey:
    """The row's key for `g` written by `daemon`; the labels JSON is key-sorted."""
    return daemon, g.name, json.dumps(g.labels or {}, sort_keys=True)


class LabelCounter:
    """`count(role, value)` -> the `Total` carrying that (role, value)'s running total.

    The value set is CLOSED: a value outside `allowed` raises (a typo is a bug in the caller, never a
    new series). The count is since this object was built; write it through `Increments`. Thread-safe.
    """

    def __init__(self, name: str, label: str, allowed: tuple[str, ...]) -> None:
        if not is_counter(name):  # a counter not named one would be SET over the row
            raise ValueError(f"{name} is a counter: its name must end {COUNTER_SUFFIX!r}")
        self.name: str = name
        self.label: str = label
        self.allowed: tuple[str, ...] = allowed
        self._n: Counter[tuple[str, str]] = Counter()
        self._lock = threading.Lock()

    def count(self, role: str, value: str) -> Total:
        """Count one (role, value); -> its running total as a `Total`."""
        if value not in self.allowed:
            raise ValueError(f"{self.name} {self.label} {value!r} is not one of {self.allowed}")
        with self._lock:
            self._n[(role, value)] += 1
            n = self._n[(role, value)]
        return Total(self.name, float(n), {"role": role, self.label: value})

    def clear(self) -> None:
        """Forget every count (a fresh process)."""
        with self._lock:
            self._n.clear()


class Increments:
    """Per process: each counter's running total already added to its row. Thread-safe.

    `reserve` before the write, `undo` if the write fails (those counts land with the next good
    write), `forget` when a series' row is deleted (a later write starts a new counter). Concurrent
    writers in one process never add the same count twice.
    """

    def __init__(self) -> None:
        self._landed: dict[SeriesKey, float] = {}
        self._lock = threading.Lock()

    def reserve(self, daemon: str, gauges: Iterable[Gauge]) -> tuple[list[Gauge], list[tuple[SeriesKey, float]]]:
        """-> (the readings to write, each counter's value replaced by its increment; the reservations
        to hand `undo` if the write fails). A Gauge, or a Total with no value, passes through
        unchanged. A running total BELOW what already landed (an older reading written late) adds 0."""
        out: list[Gauge] = []
        taken: list[tuple[SeriesKey, float]] = []
        with self._lock:
            for g in gauges:
                if not isinstance(g, Total) or g.value is None:
                    out.append(g)
                    continue
                k = series_key(daemon, g)
                total = float(g.value)
                had = self._landed.get(k)
                inc = total if had is None else max(0.0, total - had)
                self._landed[k] = total if had is None else max(had, total)
                taken.append((k, inc))
                out.append(dataclasses.replace(g, value=inc))
        return out, taken

    def undo(self, taken: Iterable[tuple[SeriesKey, float]]) -> None:
        """Give back reservations whose write failed: those counts land with the next write."""
        with self._lock:
            for k, inc in taken:
                if k in self._landed:
                    self._landed[k] -= inc

    def forget(self, daemon: str, gauges: Iterable[Gauge]) -> None:
        """A retired series (its row deleted): a later write of the same key starts a new counter."""
        with self._lock:
            for g in gauges:
                self._landed.pop(series_key(daemon, g), None)

    def clear(self) -> None:
        """Nothing landed: a fresh process, which is also what a restart looks like to the row."""
        with self._lock:
            self._landed.clear()
