"""BackgroundRuns: accept a long run, answer with its job id at once, run it in THIS process (`[sql]`).

THE DEFECT IT CLOSES. A scheduler that calls a long route synchronously lets its HTTP client's
timeout decide the verdict: a run that finished server-side reads FAILED on a ReadTimeout, so a real
failure looks identical to a slow success. `accept` opens a job row straight as `running`
(`JobStore.open_running`), starts the heartbeat on it, runs the work as a task here, and returns
the id; the caller polls the row to a terminal state and reports the SERVER's verdict
(`succeeded` with the work's result, or `failed` with the exception).

WHY IN THIS PROCESS AND NOT ON THE QUEUE. A serial FIFO worker may be hours behind a heavy kind;
running where the request already ran keeps the timing and changes only who holds the verdict.
A process that dies mid-run stops beating, and the stall line turns that into `failed` (one
attempt, never requeued onto a worker with no handler for it); `accept` runs the same reap first,
so a second call never JOINS a dead run. A graceful stop cancels the task, which fails the row
`interrupted` itself.

SINGLE-FLIGHT. `idem_key = <prefix><kind>`: a second call while one is open JOINS it when the args
match (the same id, `joined=True`) or is refused (`OtherRunOpen`). A held claim gate refuses with
`GateHeld`: nothing started, retry later.

ON THE TIMELINE. The work opens its OWN unit named after the kind (so a freshness read by name sees
the REAL outcome), and the calling request's unit, when there is one, is noted `accepted_job=<id>`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .heartbeat import STALL_S

if TYPE_CHECKING:
    from . import Unit
    from .client import JobQueue
    from .heartbeat import Heartbeat

__all__ = ["Accepted", "BackgroundRuns", "GateHeld", "OtherRunOpen", "Progress", "Work"]


class GateHeld(RuntimeError):
    """The claim gate holds (a deploy). Nothing started; retry later."""


class OtherRunOpen(RuntimeError):
    """A run of this kind with DIFFERENT args is open; joining it would report the wrong work."""

    def __init__(self, job_id: int, args: dict[str, Any] | None) -> None:
        super().__init__(f"job {job_id} is already running this kind with args {args}")
        # Not `self.args`: that is BaseException.args, and a dict there replaces the message.
        self.job_id: int = job_id
        self.open_args: dict[str, Any] | None = args


@dataclass(frozen=True)
class Accepted:
    """What `accept` answers."""

    job_id: int
    kind: str
    joined: bool  # an identical run was already open; this is its id


class Progress:
    """What the work reports as it runs: step / total / phase on the job row. `report` from the
    event loop; `from_thread` from code inside `asyncio.to_thread`, throttled to one write per
    `every_s` (the final step always writes)."""

    def __init__(
        self,
        queue: JobQueue,
        job_id: int,
        loop: asyncio.AbstractEventLoop,
        *,
        every_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.job_id: int = job_id
        self._queue, self._loop = queue, loop
        self._every_s, self._clock, self._last = every_s, clock, float("-inf")

    async def report(self, step: int, total: int | None = None, phase: str | None = None) -> None:
        """Write progress now (never raises)."""
        await self._queue.report(self.job_id, step=step, total=total, phase=phase)

    def from_thread(self, step: int, total: int | None = None, phase: str | None = None) -> None:
        """Write progress from a worker thread, throttled; fire-and-forget onto the loop."""
        now = self._clock()
        if step != total and now - self._last < self._every_s:
            return
        self._last = now
        asyncio.run_coroutine_threadsafe(self.report(step, total, phase), self._loop)


Work = Callable[[Progress], Awaitable[dict[str, Any]]]


def _no_expectation(kind: str) -> float | None:
    return None


class BackgroundRuns:
    """Accept-then-run over one `JobQueue`. Strong refs to the running tasks are held here: the event
    loop holds only weak ones, and a collected task is a run that silently stopped."""

    def __init__(
        self,
        queue: JobQueue,
        *,
        beat: Callable[[int, str], Heartbeat],
        kind_prefix: str = "background:",
        stall_s: int = STALL_S,
        expect_s: Callable[[str], float | None] = _no_expectation,
        progress_every_s: float = 15.0,
        overran_event: str = "background_run_overran",
    ) -> None:
        self.queue: JobQueue = queue
        self.kind_prefix: str = kind_prefix
        self.stall_s: int = stall_s
        self._beat, self._expect_s, self._every_s = beat, expect_s, progress_every_s
        self._overran_event = overran_event
        self.live: set[asyncio.Task[None]] = set()

    async def accept(self, kind: str, args: dict[str, Any], work: Work) -> Accepted:
        """Open the job and start `work` behind it; returns at once. Raises GateHeld / OtherRunOpen."""
        q, log = self.queue, self.queue.hooks.log
        job_kind = self.kind_prefix + kind
        async with q.sessions() as s:
            store = q.store(s)
            reaped = await store.reap_stalled(max_age_s=self.stall_s)
            if reaped["requeued"] or reaped["failed"]:
                log.warning("background_run_reaped_stalled", kind=kind, **reaped)
            jid, created, open_args = await store.open_running(
                job_kind, args=args, idem_key=job_kind, worker_id=q.worker_id
            )
            await s.commit()
        if jid is None:
            raise GateHeld(f"{kind}: the jobs claim gate is held (deploy); nothing started")
        if not created:
            if (open_args or {}) != args:
                raise OtherRunOpen(jid, open_args)
            log.info("background_run_joined", kind=kind, job_id=jid)
        else:
            task = asyncio.create_task(self._run(kind, jid, work), name=f"{job_kind}:{jid}")
            self.live.add(task)
            task.add_done_callback(self.live.discard)
            log.info("background_run_accepted", kind=kind, job_id=jid, args=args)
        if (w := q.hooks.current_unit()) is not None:
            w.note(accepted_job=jid, joined=not created)
        return Accepted(job_id=jid, kind=kind, joined=not created)

    async def _run(self, kind: str, jid: int, work: Work) -> None:
        q, hooks = self.queue, self.queue.hooks
        beat: Heartbeat | None = None
        try:
            async with hooks.unit(kind, f"{q.table}:{jid}", {}) as w:
                try:
                    beat = self._beat(jid, self.kind_prefix + kind)
                except Exception:
                    # No beat = the reaper fails a live run at the stall line; say so on the row
                    # AND the unit instead of finding out at the reap.
                    hooks.log.exception("background_run_heartbeat_failed", kind=kind, job_id=jid)
                    w.fail("heartbeat thread could not start; run not attempted")
                    await q.fail(jid, error="heartbeat thread could not start; run not attempted")
                    return
                await self._attempt(kind, jid, work, w)
        finally:
            if beat is not None:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(beat.stop)

    async def _attempt(self, kind: str, jid: int, work: Work, w: Unit) -> None:
        q, hooks = self.queue, self.queue.hooks
        t0 = time.monotonic()
        try:
            result = await work(Progress(q, jid, asyncio.get_running_loop(), every_s=self._every_s))
        except asyncio.CancelledError:
            w.fail("interrupted: service shutdown")
            await q.fail(jid, error="interrupted: the service stopped mid-run")
            raise
        except Exception as exc:
            hooks.on_failure(exc, None)
            w.fail(f"{type(exc).__name__}: {exc}")
            hooks.log.exception("background_run_failed", kind=kind, job_id=jid)
            await q.fail(jid, error=f"{type(exc).__name__}: {exc}")
            return
        self._note_overrun(w, kind, time.monotonic() - t0)
        await q.finish(jid, result=result)
        hooks.log.info("background_run_done", kind=kind, job_id=jid)

    def _note_overrun(self, w: Unit, kind: str, elapsed: float) -> None:
        """REPORT an overrun of the declared expectation, never cancel on it."""
        expect = self._expect_s(kind)
        if expect is not None and elapsed > expect:
            self.queue.hooks.log.warning(
                self._overran_event, kind=kind, elapsed_s=round(elapsed, 1), expect_s=expect, background=True
            )
            w.note(expect_s=expect, elapsed_s=round(elapsed, 1), overran=True)
