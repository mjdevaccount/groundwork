"""Pure verdicts over the job-engine types: drift against a declared tree, silent schedules, and
schedules failing run after run.

Stdlib only, no I/O, no clock of its own (`now` is the caller's). No judge parses a cron
expression: drift compares the text, and silence is read from the engine's own queue.

    drift(declared, live)        what the tree says vs what the engine holds (missing, extra, changed)
    silent(live, now, grace=)    enabled schedules with no queued firing, or one overdue past `grace`
    latest(runs, n=)             each schedule's latest `n` runs that count (a skip is not a run)
    failing(runs, is_managed_skip=)   schedules whose latest two runs both failed (or whose only run did)
    prom_lines(live, silences, now, prefix=)   the silence verdict as a Prometheus textfile

WHY SILENCE IS READ FROM THE QUEUE. An engine that fires on a cron keeps the NEXT firing of every
enabled schedule queued. Gaps between past runs say nothing a threshold can use (a schedule gated
to one weekday has a 7-day gap that is healthy); a missing or stale queued firing is the engine
having stopped, whatever the cron. A pause the engine itself reports (`paused_until` ahead of now)
is not silence. A caller that disables schedules on purpose for a window (a deploy hold) reads drift
only outside that window: during it, every held schedule is `enabled` drift by construction.

WHY FAILING WANTS TWO RUNS. One failed run is burst noise: a deploy cutover or a brief database
stall fails a whole cycle of schedules at once, and alerting on each is the alarm fatigue an alert
budget exists to prevent. A real breakage fails the next firing too. A `skipped` run is not a run
(an overlap guard that found the previous run still going, or a gate that declined to run): counted,
the skips between two failures would read a sustained failure as a blip. A failed run the CALLER
knows was refused by design (a maintenance window, a hours fence) is a managed skip, not a failure;
what marks one is the caller's, so the predicate is injected.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from . import Run

if TYPE_CHECKING:
    from . import LiveSchedule, ScheduleSpec

__all__ = [
    "DEFAULT_GRACE",
    "Change",
    "Drift",
    "Failing",
    "Silence",
    "SilenceReason",
    "drift",
    "failing",
    "latest",
    "prom_lines",
    "silent",
]

#: how far a queued firing may sit in the past before its schedule is silent: an engine under load
#: starts a firing late, so a firing a few minutes old is a busy worker, not a stopped scheduler
DEFAULT_GRACE = timedelta(minutes=30)

SilenceReason = Literal["no_next", "overdue"]

#: the fields drift compares, in report order
FIELDS = ("runnable", "is_flow", "cron", "timezone", "enabled", "args")

_METRIC = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")


@dataclass(frozen=True)
class Change:
    """One field that differs between the declared spec and the live one."""

    path: str
    field: str
    declared: object
    live: object


@dataclass(frozen=True)
class Drift:
    """`missing`: declared, not live. `extra`: live, not declared. `changed`: both, differing."""

    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    changed: tuple[Change, ...] = ()

    @property
    def clean(self) -> bool:
        return not (self.missing or self.extra or self.changed)


@dataclass(frozen=True)
class Silence:
    """An enabled schedule the engine is not going to fire: nothing queued, or a firing overdue."""

    path: str
    reason: SilenceReason
    next_at: datetime | None = None


@dataclass(frozen=True)
class Failing:
    """A schedule failing run after run. `last` is its latest run, the one that failed."""

    path: str
    last: Run


def _value(spec: ScheduleSpec, name: str) -> object:
    value: object = getattr(spec, name)
    return dict(value) if isinstance(value, Mapping) else value


def drift(declared: Iterable[ScheduleSpec], live: Iterable[LiveSchedule]) -> Drift:
    """Compare a declared set of schedules with the engine's. Paths are sorted in the result.

    A live spec whose `args` is `None` (the engine did not say) is not compared on `args`: unknown
    is not a difference. A duplicate path on either side raises, since one of the two would be
    silently ignored.
    """
    want = _by_path((s.path, s) for s in declared)
    have = _by_path((s.path, s.spec) for s in live)
    changed = []
    for path in sorted(want.keys() & have.keys()):
        for name in FIELDS:
            a, b = _value(want[path], name), _value(have[path], name)
            if name == "args" and b is None:
                continue
            if a != b:
                changed.append(Change(path, name, a, b))
    return Drift(tuple(sorted(want.keys() - have.keys())), tuple(sorted(have.keys() - want.keys())), tuple(changed))


def _by_path(rows: Iterable[tuple[str, ScheduleSpec]]) -> dict[str, ScheduleSpec]:
    out: dict[str, ScheduleSpec] = {}
    for path, spec in rows:
        if path in out:
            raise ValueError(f"schedule {path!r} appears twice")
        out[path] = spec
    return out


def silent(live: Iterable[LiveSchedule], now: datetime, *, grace: timedelta = DEFAULT_GRACE) -> list[Silence]:
    """Every enabled, unpaused schedule with no queued firing, or whose firing is older than
    `now - grace`. Sorted by path. `now` must carry a timezone; `grace` must not be negative."""
    if now.utcoffset() is None:
        raise ValueError("now must carry a timezone")
    if grace < timedelta(0):
        raise ValueError("grace must not be negative")
    out: list[Silence] = []
    for s in sorted(live, key=lambda s: s.path):
        if not s.spec.enabled or (s.paused_until is not None and s.paused_until > now):
            continue
        if s.next_at is None:
            out.append(Silence(s.path, "no_next"))
        elif s.next_at < now - grace:
            out.append(Silence(s.path, "overdue", s.next_at))
    return out


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def prom_lines(live: Iterable[LiveSchedule], silences: Iterable[Silence], now: datetime, *, prefix: str) -> str:
    """The silence verdict as Prometheus text exposition, for a node-exporter textfile.

    `{prefix}_schedule_silent{schedule=...}` is 1 or 0 for every enabled schedule;
    `{prefix}_schedules_enabled` and `{prefix}_schedules_silent` are the counts;
    `{prefix}_silent_checked_timestamp_seconds` is when the verdict was read, the series an outside
    staleness rule watches (a checker that stopped writes nothing, so its last verdict cannot pass
    for a fresh one). The metric prefix is the caller's.
    """
    if not _METRIC.match(prefix):
        raise ValueError(f"metric prefix {prefix!r} is not a Prometheus metric name")
    if now.utcoffset() is None:
        raise ValueError("now must carry a timezone")
    quiet = {s.path for s in silences}
    enabled = sorted(s.path for s in live if s.spec.enabled)
    lines = [
        f"# HELP {prefix}_schedule_silent 1 when an enabled schedule has no queued firing or an overdue one.",
        f"# TYPE {prefix}_schedule_silent gauge",
        *(f'{prefix}_schedule_silent{{schedule="{_label(p)}"}} {int(p in quiet)}' for p in enabled),
        f"# HELP {prefix}_schedules_enabled Enabled schedules the engine holds.",
        f"# TYPE {prefix}_schedules_enabled gauge",
        f"{prefix}_schedules_enabled {len(enabled)}",
        f"# HELP {prefix}_schedules_silent Enabled schedules judged silent.",
        f"# TYPE {prefix}_schedules_silent gauge",
        f"{prefix}_schedules_silent {len(quiet & set(enabled))}",
        f"# HELP {prefix}_silent_checked_timestamp_seconds When the silence verdict was read.",
        f"# TYPE {prefix}_silent_checked_timestamp_seconds gauge",
        f"{prefix}_silent_checked_timestamp_seconds {int(now.timestamp())}",
    ]
    return "\n".join(lines) + "\n"


def _newest_first(r: Run) -> datetime:
    return r.started_at or r.created_at


def latest(runs: Iterable[Run], *, n: int = 2) -> dict[str, list[Run]]:
    """Each schedule's latest `n` runs, newest first, keyed by schedule path in the order of each
    schedule's latest run (newest first). Only a run a schedule fired counts (an ad-hoc run is not
    a schedule's); a `skipped` run is not a run. Runs are ordered by start (creation when the start
    is unknown); the sort is stable, so ties keep the caller's order."""
    if n < 1:
        raise ValueError("n must be at least 1")
    out: dict[str, list[Run]] = {}
    for r in sorted(runs, key=_newest_first, reverse=True):
        if r.schedule is None or r.state == "skipped":
            continue
        kept = out.setdefault(r.schedule, [])
        if len(kept) < n:
            kept.append(r)
    return {path: kept for path, kept in out.items() if kept}


def failing(runs: Iterable[Run], *, is_managed_skip: Callable[[Run], bool]) -> list[Failing]:
    """Every schedule whose latest run did not succeed and whose run before it did not either (a
    schedule with one run in `runs` fails on that one), minus those whose latest run
    `is_managed_skip`. In the order of each schedule's latest run, newest first.

    `is_managed_skip` is asked about a schedule's latest run only once the two-run rule has already
    found it failing, at most once per schedule, so a predicate that reads the run's stored result
    costs one read per failing schedule, not one per run. A predicate that cannot tell should
    return False: the failure stands. A `canceled` run counts as not succeeding.
    """
    out: list[Failing] = []
    for path, kept in latest(runs, n=2).items():
        if any(r.state == "success" for r in kept):
            continue
        if is_managed_skip(kept[0]):
            continue
        out.append(Failing(path, kept[0]))
    return out
