"""The step journal: what a job has already finished, so a retry does not redo it (extra `[sql]`).

The stall reaper rescues a job whose worker stopped breathing by putting it back on the queue, and
that restarts it from its first line: the job row carries a progress COUNTER, not a record of what
completed. For a multi-hour job, replaying finished steps costs hours and repeats side effects that
were never built to be idempotent. USAGE, explicit rather than a decorator::

    journal = StepJournal(sessions, "app.job_steps")
    done = await journal.completed(job_id)            # one read for the whole job
    async with journal.step(job_id, "slice:2026-08-31", done=done) as todo:
        if todo:
            await do_the_expensive_thing()

A context manager cannot skip its own block, so the caller's `if` does: honest control flow.

WHAT IS NOT RECORDED IS AS LOAD-BEARING AS WHAT IS. A step that RAISED is not written: its absence
is exactly what makes the retry run it again. And the skip is a WHITELIST of states (`TERMINAL`),
not "is there a row": a row written for a step that STARTED and never finished (a start stamp, the
obvious next extension) must not read as a completion, so an unknown status runs the step. Re-running
costs time; skipping loses work that was never done.

FAIL OPEN, AND SAY SO. An unreadable journal returns nothing done (the work is redone, which is
what happens with no journal at all); a failed write costs a replay next time. Both call the
`degraded` hook, because a job that silently lost its resume point must not report a clean run.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from platform_kit.sqlkit import qualified

from . import Hooks

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from . import SessionFactory

__all__ = ["TERMINAL", "StepJournal"]

#: The step states that mean DO NOT RUN THIS AGAIN. Anything else, including a status invented
#: later, runs the step.
TERMINAL = ("done", "skipped")


class StepJournal:
    """The completed-step record over the caller's table (`store.ddl(..., steps_table=)`)."""

    def __init__(self, sessions: SessionFactory, table: str, *, hooks: Hooks | None = None) -> None:
        self._sessions = sessions
        self.table: str = qualified(table, "step journal table")
        self._hooks = hooks or Hooks()

    async def completed(self, job_id: int) -> set[str]:
        """Every step key this job must NOT run again, across all attempts (one read per job)."""
        try:
            async with self._sessions() as s:
                rows = await s.execute(
                    text(f"SELECT step_key FROM {self.table} WHERE job_id = :j AND status = ANY(:ok)"),
                    {"j": job_id, "ok": list(TERMINAL)},
                )
                return {r[0] for r in rows}
        except Exception:
            self._hooks.log.warning("job_journal_unreadable", job_id=job_id)
            self._hooks.degraded("job journal unreadable — steps may be redone")
            return set()

    async def mark_done(
        self, job_id: int, step_key: str, *, attempt: int = 1, result: dict[str, Any] | None = None
    ) -> None:
        """Record a step finished. ON CONFLICT DO NOTHING, not an upsert: the FIRST completion is the
        true one, and overwriting it would erase the evidence (`attempt`) that the journal saved work."""
        try:
            async with self._sessions() as s:
                await s.execute(
                    text(f"""
                        INSERT INTO {self.table} (job_id, step_key, attempt, result)
                        VALUES (:j, :k, :a, CAST(:r AS jsonb))
                        ON CONFLICT (job_id, step_key) DO NOTHING
                    """),
                    {"j": job_id, "k": step_key, "a": attempt, "r": json.dumps(result) if result is not None else None},
                )
                await s.commit()
        except Exception:
            self._hooks.log.warning("job_journal_write_failed", job_id=job_id, step=step_key)
            self._hooks.degraded(f"job journal write failed for step {step_key}")

    @contextlib.asynccontextmanager
    async def step(
        self, job_id: int | None, step_key: str, *, attempt: int = 1, done: set[str] | None = None
    ) -> AsyncIterator[bool]:
        """Yield True when the step still needs doing; record it on a clean exit.

        `done` is the set from one `completed()` read (else this reads per step). A job_id of None
        (work outside the queue: an admin call, a test) yields True and journals nothing."""
        if job_id is None:
            yield True
            return
        already = done if done is not None else await self.completed(job_id)
        if step_key in already:
            self._hooks.log.info("job_step_skipped", job_id=job_id, step=step_key)
            yield False
            return
        yield True
        # Reached only when the body did NOT raise: an exception propagates past this line and the
        # step stays unrecorded, so the retry runs it again. No try/finally, on purpose.
        await self.mark_done(job_id, step_key, attempt=attempt)
