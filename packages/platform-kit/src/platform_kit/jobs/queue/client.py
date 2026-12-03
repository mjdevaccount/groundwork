"""JobQueue: enqueue, report progress (and learn of a cancel), finalize, read (extra `[sql]`).

EVERY CALL OPENS ITS OWN SESSION AND COMMITS AT ONCE, on purpose: the tracked work may hold a
long-lived transaction, and progress must be VISIBLE to a reader while the work is still running.
So the queue never shares the caller's session.

THE FAILURE POSTURES DIFFER ON PURPOSE.
  * `enqueue` RAISES `JobEnqueueFailed`: a job the caller cannot watch has not been queued, and a
    sentinel id answered as "queued" is a lie with a type signature.
  * `report` / `checkpoint` / the finalizers never raise: progress reporting must not fail the work
    it describes (a failed report returns "no cancel" and logs `job_report_failed`).

RETRY-SAFE KINDS. A stalled job is requeued only when its kind is listed retry-safe (its re-run
converges: it upserts, or appends a versioned row readers order by, and has no external side
effect); every other kind gets one attempt and a stall is terminal. Opt-in, because "run it again"
is safe only where idempotency was designed in, and the list is where an author states they checked.

THE PHASE CLOCK. The row's `phase` is last-write-wins, so "which phase took the forty minutes" is
structurally unanswerable from it. `checkpoint` banks elapsed time against the phase that just
ENDED, in process (one dict write on a path that already runs per step), and `take_phase_ms` hands
the totals over once at the end: the worker notes them on the run's unit, which is also where the
ETA model reads its history from.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from . import Hooks, JobCanceled, JobEnqueueFailed
from .eta import EtaTracker, PhaseState, _no_history
from .heartbeat import HEARTBEAT_S, MEM_SAMPLE_S, STALL_S, Heartbeat, Writer, cgroup_mem
from .store import JobStore

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from . import SessionFactory

__all__ = ["JobQueue", "PhaseClock"]


class PhaseClock:
    """{job_id: (current phase, monotonic start of it, {phase: banked ms})}, process-local: it only
    has to survive one job on one worker, and a table would be a second write per checkpoint."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._phases: dict[int, PhaseState] = {}

    def get(self, job_id: int) -> PhaseState | None:
        """The job's current entry, or None."""
        return self._phases.get(job_id)

    def accumulate(self, job_id: int, phase: str | None) -> None:
        """On a phase CHANGE, add the time since the previous change to the previous phase."""
        if job_id <= 0 or phase is None:
            return
        now = self._clock()
        prev = self._phases.get(job_id)
        if prev is None:
            self._phases[job_id] = (phase, now, {})
            return
        prev_phase, started, totals = prev
        if prev_phase == phase:
            return
        if prev_phase is not None:
            totals[prev_phase] = totals.get(prev_phase, 0) + int((now - started) * 1000)
        self._phases[job_id] = (phase, now, totals)

    def take(self, job_id: int) -> dict[str, int] | None:
        """Close the open phase and hand back the totals, clearing the job's state. None when nothing
        was recorded: an empty dict on every run would make the field unreadable at a glance."""
        prev = self._phases.pop(job_id, None)
        if prev is None:
            return None
        phase, started, totals = prev
        if phase is not None:
            totals[phase] = totals.get(phase, 0) + int((self._clock() - started) * 1000)
        return totals or None


class JobQueue:
    """One job table, bound to a session factory and the caller's telemetry."""

    def __init__(
        self,
        sessions: SessionFactory,
        table: str,
        *,
        worker_id: str,
        gate_table: str | None = None,
        retry_safe: Iterable[str] = (),
        retry_attempts: int = 2,
        hooks: Hooks | None = None,
        stall_s: int = STALL_S,
        heartbeat_s: float = HEARTBEAT_S,
        eta_history: Callable[[str], Awaitable[Iterable[Mapping[str, float | None]]]] = _no_history,
        phases: PhaseClock | None = None,
    ) -> None:
        self.sessions = sessions
        self.table: str = table
        self.gate_table: str | None = gate_table
        self.worker_id: str = worker_id
        self.retry_safe: frozenset[str] = frozenset(retry_safe)
        self.retry_attempts = retry_attempts
        self.hooks: Hooks = hooks or Hooks()
        if stall_s < 2 * heartbeat_s:
            raise ValueError(f"stall_s={stall_s} must be at least two beats ({heartbeat_s}s each)")
        #: ONE stall line for every reaper over this table (the worker's and `BackgroundRuns`'s):
        #: `reap_stalled` sweeps the whole table, so two lines would let the shorter one fail the
        #: other's healthy jobs.
        self.stall_s: int = stall_s
        self.heartbeat_s: float = heartbeat_s
        self.eta: EtaTracker = EtaTracker(eta_history, hooks=self.hooks)
        self.phases: PhaseClock = phases or PhaseClock()
        JobStore(None, table, gate_table=gate_table)  # validate the names now, not at first use

    def store(self, session: Any) -> JobStore:
        """A `JobStore` over `session`, with this queue's tables and trace hook."""
        return JobStore(session, self.table, gate_table=self.gate_table, trace_id=self.hooks.trace_id)

    def beat(
        self,
        job_id: int,
        kind: str,
        writer: Writer,
        *,
        sample: Callable[[], tuple[int, int] | None] = cgroup_mem,
        sample_s: float = MEM_SAMPLE_S,
    ) -> Heartbeat:
        """Start a heartbeat for `job_id` at this queue's interval, logging through this queue's hooks.
        Raises when the thread cannot start (the caller falls back or refuses the run)."""
        return Heartbeat(
            job_id,
            kind,
            writer=writer,
            hooks=self.hooks,
            sample=sample,
            heartbeat_s=self.heartbeat_s,
            sample_s=sample_s,
        ).start()

    def default_attempts(self, kind: str) -> int:
        """How many times `kind` may be attempted before a stall is terminal."""
        return self.retry_attempts if kind in self.retry_safe else 1

    async def enqueue(
        self,
        kind: str,
        *,
        args: dict[str, Any] | None = None,
        total: int | None = None,
        max_attempts: int | None = None,
    ) -> int:
        """Create a QUEUED job; returns its id. Raises `JobEnqueueFailed` when it was not recorded."""
        try:
            async with self.sessions() as s:
                jid = await self.store(s).create(
                    kind,
                    args=args,
                    total=total,
                    max_attempts=max_attempts if max_attempts is not None else self.default_attempts(kind),
                )
                await s.commit()
                return jid
        except Exception as exc:
            self.hooks.log.exception("job_enqueue_failed", kind=kind)
            raise JobEnqueueFailed(f"could not queue {kind}: {exc}") from exc

    async def report(
        self,
        job_id: int,
        *,
        step: int,
        total: int | None = None,
        phase: str | None = None,
        eta_seconds: int | None = None,
    ) -> bool:
        """Commit a progress update; True when a cancel was requested. A non-positive id or a
        tracking error is a no-op that returns False."""
        if job_id <= 0:
            return False
        try:
            async with self.sessions() as s:
                cancel = await self.store(s).report(
                    job_id, step=step, total=total, phase=phase, eta_seconds=eta_seconds
                )
                await s.commit()
                return cancel
        except Exception:
            self.hooks.log.warning("job_report_failed", job_id=job_id)
            return False

    async def checkpoint(
        self, job_id: int, *, step: int, total: int | None = None, phase: str | None = None, msg: str | None = None
    ) -> None:
        """Report progress (with the ETA, when the model can say) and raise `JobCanceled(msg)` if a
        cancel was requested. `msg=None` raises a bare `JobCanceled()`."""
        self.phases.accumulate(job_id, phase)
        eta = self.eta.observe(job_id, step=step, total=total, state=self.phases.get(job_id))
        if await self.report(job_id, step=step, total=total, phase=phase, eta_seconds=eta):
            raise JobCanceled(msg) if msg is not None else JobCanceled()

    def take_phase_ms(self, job_id: int) -> dict[str, int] | None:
        """The job's per-phase totals, once (see `PhaseClock.take`)."""
        return self.phases.take(job_id)

    async def finish(self, job_id: int, *, result: dict[str, Any] | None = None) -> None:
        """-> succeeded. Judges the published ETAs against this finish first."""
        self.eta.note_success(job_id)
        await self._finalize(job_id, "finish", result=result)

    async def fail(self, job_id: int, *, error: str) -> None:
        """-> failed."""
        await self._finalize(job_id, "fail", error=error)

    async def cancel(self, job_id: int) -> None:
        """-> canceled."""
        await self._finalize(job_id, "cancel")

    async def _finalize(
        self, job_id: int, how: str, *, result: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        if job_id <= 0:
            return
        try:
            async with self.sessions() as s:
                store = self.store(s)
                if how == "finish":
                    await store.finish(job_id, result=result)
                elif how == "fail":
                    await store.fail(job_id, error=error or "error")
                else:
                    await store.mark_canceled(job_id)
                await s.commit()
        except Exception:
            self.hooks.log.warning("job_finalize_failed", job_id=job_id, how=how)

    async def recent(self, limit: int) -> list[dict[str, Any]]:
        """Recent jobs, open first."""
        async with self.sessions() as s:
            return await self.store(s).recent(limit=limit)

    async def get(self, job_id: int) -> dict[str, Any] | None:
        """One job, or None."""
        async with self.sessions() as s:
            return await self.store(s).get(job_id)

    async def request_cancel(self, job_id: int) -> bool:
        """Flag a live job to cancel; True when the flag moved."""
        async with self.sessions() as s:
            flipped = await self.store(s).request_cancel(job_id)
            await s.commit()
        return flipped

    async def reap_stalled(self, max_age_s: int) -> dict[str, int]:
        """Requeue (retryable) or fail (exhausted) running jobs whose heartbeat went stale."""
        async with self.sessions() as s:
            out = await self.store(s).reap_stalled(max_age_s=max_age_s)
            await s.commit()
        return out
