"""The job queue's test rig: a real Postgres schema with the job, gate and step tables, a recording
unit and logger, and a session factory that always fails (the fail-open paths)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.jobs.queue import Hooks
from platform_kit.jobs.queue.client import JobQueue
from platform_kit.jobs.queue.store import ddl

from ...pg import scratch_schema

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping


@dataclass
class Rec:
    """A recording `Unit`."""

    name: str = ""
    ref: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    canceled: bool = False

    def note(self, **attrs: Any) -> None:
        self.notes.update(attrs)

    def fail(self, error: str) -> None:
        self.failed.append(error)

    def cancelled(self) -> None:
        self.canceled = True


@dataclass
class Log:
    """A recording `JobLog`: (level, event, fields)."""

    lines: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)

    def info(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("info", event, kw))

    def warning(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("warning", event, kw))

    def exception(self, event: str, /, **kw: Any) -> None:
        self.lines.append(("exception", event, kw))

    def events(self) -> list[str]:
        return [e for _, e, _ in self.lines]


@dataclass
class Tel:
    """Everything the hooks saw."""

    units: list[Rec] = field(default_factory=list)
    failures: list[tuple[Any, Any]] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    log: Log = field(default_factory=Log)
    current: Rec | None = None
    trace: str | None = "trace-1"

    def hooks(self) -> Hooks:
        @asynccontextmanager
        async def unit(name: str, ref: str, attrs: Mapping[str, Any]) -> AsyncIterator[Rec]:
            u = Rec(name=name, ref=ref, attrs=dict(attrs))
            self.units.append(u)
            yield u

        return Hooks(
            unit=unit,
            current_unit=lambda: self.current,
            on_failure=lambda e, t: self.failures.append((e, t)),
            degraded=self.degraded.append,
            trace_id=lambda: self.trace,
            log=self.log,
        )


def broken_sessions() -> Any:
    """A session factory whose every session fails on entry."""

    @asynccontextmanager
    async def fail() -> AsyncIterator[Any]:
        raise RuntimeError("database down")
        yield  # pragma: no cover - unreachable, makes this a generator

    return fail


@asynccontextmanager
async def tables() -> AsyncIterator[tuple[Any, str]]:
    """(session maker, schema) with `<schema>.jobs`, `<schema>.gate` (row present, open) and
    `<schema>.steps` created."""
    async with scratch_schema() as (maker, schema):
        async with maker() as s:
            for stmt in ddl(f"{schema}.jobs", gate_table=f"{schema}.gate", steps_table=f"{schema}.steps"):
                await s.execute(text(stmt))
            await s.execute(text(f"INSERT INTO {schema}.gate (id, active) VALUES (1, false)"))
            await s.commit()
        yield maker, schema


def queue(maker: Any, schema: str, tel: Tel, **kw: Any) -> JobQueue:
    return JobQueue(maker, f"{schema}.jobs", worker_id="w1", gate_table=f"{schema}.gate", hooks=tel.hooks(), **kw)


async def hold_gate(maker: Any, schema: str, *, minutes: int = 5) -> None:
    async with maker() as s:
        await s.execute(
            text(
                f"UPDATE {schema}.gate SET active=true, reason='deploy', set_by='ci', "
                f"until=now() + make_interval(mins => {minutes}) WHERE id=1"
            )
        )
        await s.commit()


async def row(maker: Any, schema: str, job_id: int) -> dict[str, Any]:
    async with maker() as s:
        res = await s.execute(text(f"SELECT * FROM {schema}.jobs WHERE id=:i"), {"i": job_id})
        return dict(res.mappings().one())


async def age_heartbeat(maker: Any, schema: str, job_id: int, *, seconds: int = 600) -> None:
    async with maker() as s:
        await s.execute(
            text(f"UPDATE {schema}.jobs SET heartbeat_at = now() - make_interval(secs => :s) WHERE id=:i"),
            {"s": seconds, "i": job_id},
        )
        await s.commit()
