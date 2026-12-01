"""The job-engine port: the value types a scheduler speaks, and the reads every engine answers.

Stdlib only. A caller reads a workflow engine through `Engine` and never through the engine's own
client, so the engine is swappable and a fake one (`platform_kit.testing.jobs.FakeEngine`) runs the
same conformance suite as the real adapter (`platform_kit.windmill.client.WindmillEngine`).

    ScheduleSpec   what a schedule IS: path, the runnable it fires, cron, zone, enabled, args
    Runnable       a deployed script or flow a schedule can fire, and the inputs it declares
    LiveSchedule   a spec as the engine holds it now, with its next queued firing and any pause
    Run            one finished top-level (or child) run, in a closed state list
    EngineBlind    the engine could not be read: unreachable, refused, not found, or answered junk
    WriteIntent    one change about to be made to the engine's live state: verb, target, value digest
    AuditSink      where a writer records each intent BEFORE it writes, and the outcome after

Rules: unknown is `None`, never a default (`ScheduleSpec.args` is `None` when the engine did not
say, which is not `{}`); every datetime carries a timezone (a naive one raises); values are
frozen. The pure judges over these types (drift against a declared tree, silent schedules) are
`platform_kit.jobs.judge`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Literal, Protocol, runtime_checkable

__all__ = [
    "BLIND_REASONS",
    "RUN_STATES",
    "WRITE_VERBS",
    "AuditSink",
    "BlindReason",
    "Engine",
    "EngineBlind",
    "LiveSchedule",
    "Run",
    "RunState",
    "Runnable",
    "ScheduleSpec",
    "WriteIntent",
    "WriteVerb",
    "exact_path",
    "value_digest",
]

RunState = Literal["success", "failure", "canceled", "skipped"]
RUN_STATES: tuple[RunState, ...] = ("success", "failure", "canceled", "skipped")

#: why a read failed: no answer at all, a refused credential, no such object, a non-2xx answer, an
#: answer that is not the documented shape, or a listing that never ended within the page cap
BlindReason = Literal["unreachable", "auth", "not_found", "http", "bad_response", "truncated"]
BLIND_REASONS: tuple[BlindReason, ...] = ("unreachable", "auth", "not_found", "http", "bad_response", "truncated")


def exact_path(name: str, value: str | None) -> None:
    """Refuse a `runs()` path filter that is not ONE exact path. An engine may read a filter as a
    list (Windmill splits it on `,`) with `!` negating an item, so `"a,b"` or `"!a"` would widen or
    invert the read instead of narrowing it; an empty filter would read as no filter at all."""
    if value is not None and (not value or "," in value or value.startswith("!")):
        raise ValueError(f"{name} must name one exact path, got {value!r}")


def _aware(name: str, value: datetime | None) -> None:
    if value is not None and value.utcoffset() is None:
        raise ValueError(f"{name} must carry a timezone, got naive {value.isoformat()}")


@dataclass(frozen=True)
class ScheduleSpec:
    """A schedule as declared: `path` is its own id; `runnable` is the script or flow it fires.

    `cron` is the engine's expression, compared as text (no parser: the judges never evaluate it).
    `args` is `None` when unknown (an engine whose listing omits them), never `{}`; a mapping is
    copied into a read-only view.
    """

    path: str
    runnable: str
    is_flow: bool
    cron: str
    timezone: str
    enabled: bool
    args: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if not self.path or not self.runnable:
            raise ValueError("a schedule needs a path and a runnable")
        if self.args is not None:
            object.__setattr__(self, "args", MappingProxyType(dict(self.args)))


@dataclass(frozen=True)
class Runnable:
    """A deployed script or flow: what a schedule's `runnable` names. `edited_at` is when the
    deployed version was made (None: the engine did not say). `inputs` maps each input the runnable
    declares to its schema, as the engine stores it (None: not read -- a listing omits it; `{}`:
    read, and it declares none); a mapping is copied into a read-only view."""

    path: str
    is_flow: bool
    edited_at: datetime | None = None
    inputs: Mapping[str, Mapping[str, object]] | None = None

    def __post_init__(self) -> None:
        if not self.path:
            raise ValueError("a runnable needs a path")
        _aware("edited_at", self.edited_at)
        if self.inputs is not None:
            frozen = {k: MappingProxyType(dict(v)) for k, v in self.inputs.items()}
            object.__setattr__(self, "inputs", MappingProxyType(frozen))


@dataclass(frozen=True)
class LiveSchedule:
    """A spec as the engine holds it now. `next_at` is the earliest queued firing (None: nothing is
    queued); `paused_until` is a pause the engine itself reports (None: not paused, or not read where
    it cannot change a verdict -- an adapter may read it only for an enabled schedule whose firing is
    missing or due at read time)."""

    spec: ScheduleSpec
    next_at: datetime | None = None
    paused_until: datetime | None = None

    def __post_init__(self) -> None:
        _aware("next_at", self.next_at)
        _aware("paused_until", self.paused_until)

    @property
    def path(self) -> str:
        return self.spec.path


@dataclass(frozen=True)
class Run:
    """One finished run. `runnable` is the script or flow it ran (None: the engine did not say, as
    for an ad-hoc preview); `schedule` is the schedule that fired it (None: fired some other way);
    `parent` is the run it is a step of (None: a top-level run)."""

    id: str
    state: RunState
    created_at: datetime
    runnable: str | None = None
    schedule: str | None = None
    parent: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.state not in RUN_STATES:
            raise ValueError(f"run state {self.state!r} is not one of {', '.join(RUN_STATES)}")
        for name in ("created_at", "started_at", "ended_at"):
            _aware(name, getattr(self, name))


class EngineBlind(Exception):
    """The engine could not be read. `reason` is one of `BLIND_REASONS`; `status` is the HTTP
    status when there was one. A caller reports blind; it never reads it as "nothing there"."""

    def __init__(self, reason: BlindReason, detail: str = "", *, status: int | None = None) -> None:
        if reason not in BLIND_REASONS:
            raise ValueError(f"blind reason {reason!r} is not one of {', '.join(BLIND_REASONS)}")
        self.reason: BlindReason = reason
        self.status: int | None = status
        self.detail: str = detail
        code = f" {status}" if status is not None else ""
        super().__init__(f"{reason}{code}: {detail}" if detail else f"{reason}{code}")


@runtime_checkable
class Engine(Protocol):
    """The reads every engine answers. Each raises `EngineBlind` when it cannot answer.

    `schedules()` is every schedule with its queued firing; `schedule(path)` is one schedule as
    declared, with its `args` read (`not_found` when there is none). `runnables()` is every deployed
    script and flow (an archived or never-deployed one is not in it), `inputs` unread (`None`);
    `runnable(path, is_flow=)` is one, with its `inputs` read.

    `runs()` returns the EXECUTIONS that STARTED after `since` (a run that never started is not in
    it; neither is a job the engine files under a runnable without running it, such as a lockfile
    resolution, an editor preview or a deploy hook), newest first; `top_level` keeps only runs with
    no parent; `schedule` keeps one schedule's, `runnable` one runnable's.
    `result()` is a finished run's result value as the engine stores it.
    """

    def schedules(self) -> list[LiveSchedule]: ...

    def schedule(self, path: str) -> ScheduleSpec: ...

    def runnables(self) -> list[Runnable]: ...

    def runnable(self, path: str, *, is_flow: bool) -> Runnable: ...

    def runs(
        self,
        *,
        since: datetime,
        schedule: str | None = None,
        runnable: str | None = None,
        top_level: bool = True,
    ) -> list[Run]: ...

    def result(self, run_id: str) -> object: ...

    def version(self) -> str: ...


#: the changes a writer makes: today one, a workspace variable's value. A verb joins when a
#: consumer needs it (a verb no caller invokes is a guard nothing fires).
WriteVerb = Literal["set_variable"]
WRITE_VERBS: tuple[WriteVerb, ...] = ("set_variable",)


def value_digest(value: str) -> str:
    """The first 12 hex digits of the value's sha256: enough to tell two values apart in an audit
    row, never enough to recover a secret. The value itself is never recorded."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class WriteIntent:
    """One change about to be made: `verb` on `target` (a path), the new value's `digest`
    (`value_digest`; None: the verb carries no value), decided at `at`."""

    verb: WriteVerb
    target: str
    at: datetime
    digest: str | None = None

    def __post_init__(self) -> None:
        if self.verb not in WRITE_VERBS:
            raise ValueError(f"write verb {self.verb!r} is not one of {', '.join(WRITE_VERBS)}")
        if not self.target:
            raise ValueError("a write needs a target")
        if self.at.utcoffset() is None:
            raise ValueError(f"at must carry a timezone, got naive {self.at.isoformat()}")


@runtime_checkable
class AuditSink(Protocol):
    """Where a writer records what it does to the engine, in the CONSUMER's own append-only store.

    `before(intent)` is called before the request is sent; if it raises, nothing is sent (no row,
    no write). `after(intent, error)` is called once the engine has answered: `error` is None when
    the write landed, the `EngineBlind` when it did not. If `after` raises, the write has already
    happened: the writer re-raises, so the caller knows the record is incomplete.
    """

    def before(self, intent: WriteIntent) -> None: ...

    def after(self, intent: WriteIntent, error: EngineBlind | None) -> None: ...
