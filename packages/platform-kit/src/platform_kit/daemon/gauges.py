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
  exposition_line    one Prometheus text-exposition line, labels sorted and escaped, NaN spelled
  render_rows        the store's rows as exposition text: one `# TYPE` per family (counter or gauge),
                     an optional derived age per daemon, and a COUNT of the rows it could not render

Standard library only. The store and its statements are `platform_kit.daemon.gauge_store`; the
driver is the caller's.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from platform_kit.textfile import escape_label as _escape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

__all__ = [
    "COUNTER_SUFFIX",
    "LABEL_RE",
    "NAME_RE",
    "AgeSeries",
    "Gauge",
    "Increments",
    "LabelCounter",
    "SeriesKey",
    "Total",
    "exposition_line",
    "is_counter",
    "render_rows",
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
    new series), unless `other` names the member of `allowed` such a value is counted under (for
    values the caller does not choose, such as a failure reason a library reports: counted and
    bounded, never dropped and never a new series). The count is since this object was built;
    write it through `Increments`. Thread-safe.
    """

    def __init__(self, name: str, label: str, allowed: tuple[str, ...], *, other: str | None = None) -> None:
        if not is_counter(name):  # a counter not named one would be SET over the row
            raise ValueError(f"{name} is a counter: its name must end {COUNTER_SUFFIX!r}")
        if other is not None and other not in allowed:
            raise ValueError(f"{name}: other={other!r} must be one of {allowed}")
        self.name: str = name
        self.label: str = label
        self.allowed: tuple[str, ...] = allowed
        self.other: str | None = other
        self._n: Counter[tuple[str, str]] = Counter()
        self._lock = threading.Lock()

    def count(self, role: str, value: str) -> Total:
        """Count one (role, value); -> its running total as a `Total`."""
        if value not in self.allowed:
            if self.other is None:
                raise ValueError(f"{self.name} {self.label} {value!r} is not one of {self.allowed}")
            value = self.other
        with self._lock:
            self._n[(role, value)] += 1
            n = self._n[(role, value)]
        return Total(self.name, float(n), {"role": role, self.label: value})

    def totals(self, roles: Iterable[str]) -> list[Total]:
        """Every (role, value) running total for `roles` x `allowed`, ZEROS INCLUDED: a series that was
        counted and saw nothing reads 0, never absent (so its absence means the writer stopped)."""
        with self._lock:
            snap = dict(self._n)
        return [
            Total(self.name, float(snap.get((r, v), 0)), {"role": r, self.label: v})
            for r in roles
            for v in self.allowed
        ]

    def snapshot(self) -> dict[tuple[str, str], int]:
        """{(role, value): count} for every pair counted at least once."""
        with self._lock:
            return dict(self._n)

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


# -- the text exposition ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AgeSeries:
    """The derived per-daemon age `render_rows` appends: `name{daemon} = now - newest observed_at`.

    It is what tells a daemon that STOPPED writing from one that writes "blocked": its readings keep
    their last values, but its age grows. `help` is the `# HELP` text, the caller's words.
    """

    name: str
    help: str


def exposition_line(name: str, labels: Mapping[str, object], value: float) -> str:
    """One exposition line: labels sorted by key and escaped; NaN spelled `NaN` (repr gives `nan`)."""
    val = "NaN" if math.isnan(value) else repr(value)
    if not labels:
        return f"{name} {val}"
    body = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items()))
    return f"{name}{{{body}}} {val}"


def _row_line(row: Mapping[str, Any]) -> tuple[str, str, dt.datetime]:
    """(line, daemon, observed_at) for one store row, or raise; the caller counts the raise."""
    name, daemon = str(row["name"]), str(row["daemon"])
    labels = row.get("labels") or {}
    if isinstance(labels, str):  # jsonb decoded by one driver, JSON text from another
        labels = json.loads(labels)
    if (why := shape_error(daemon, name, labels)) is not None:
        raise ValueError(why)
    value = float("nan") if row["value"] is None else float(row["value"])  # NULL = observed, unknown
    at = row["observed_at"]
    if not isinstance(at, dt.datetime):
        raise TypeError(f"observed_at is not a timestamp on {name}")
    return exposition_line(name, {"daemon": daemon, **labels}, value), daemon, at


def render_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    now: dt.datetime | None = None,
    live: Iterable[Mapping[str, Any]] = (),
    age: AgeSeries | None = None,
    on_error: Callable[[Mapping[str, Any], Exception], None] | None = None,
) -> tuple[list[str], int]:
    """-> (exposition lines, how many rows could not be rendered). Pure: no I/O, no module state.

    A row is a mapping with `daemon`, `name`, `labels` (a dict, or its JSON text), `value` (None
    renders NaN) and `observed_at` (an aware datetime); `daemon` renders as the `daemon` label.
    Families are sorted by name, each with one `# TYPE` (`counter` for a `_total` name), its lines
    in row order. A row that cannot render is COUNTED and handed to `on_error`, never dropped
    silently: a series nobody can see is one no rule over it can fire on.

    `live` rows are the rendering process's OWN readings, same shape: they join their families but
    never the age, which they would hold at zero. `age` set: after the families, the derived age
    of each daemon's newest stored row, sorted by daemon, rounded to 0.1s.
    """
    at_now = now or dt.datetime.now(dt.UTC)
    seen: dict[str, list[str]] = {}
    newest: dict[str, dt.datetime] = {}
    errors = 0
    for row, is_live in [*((r, False) for r in rows), *((r, True) for r in live)]:
        try:
            line, daemon, at = _row_line(row)
        except Exception as exc:  # every failure is the same outcome: counted, reported
            errors += 1
            if on_error is not None:
                on_error(row, exc)
            continue
        seen.setdefault(str(row["name"]), []).append(line)
        if not is_live and (daemon not in newest or at > newest[daemon]):
            newest[daemon] = at
    out: list[str] = []
    for name in sorted(seen):
        out += [f"# TYPE {name} {'counter' if is_counter(name) else 'gauge'}", *seen[name]]
    if age is not None and newest:
        out += [f"# HELP {age.name} {age.help}", f"# TYPE {age.name} gauge"]
        out += [
            exposition_line(age.name, {"daemon": d}, round((at_now - at).total_seconds(), 1))
            for d, at in sorted(newest.items())
        ]
    return out, errors
