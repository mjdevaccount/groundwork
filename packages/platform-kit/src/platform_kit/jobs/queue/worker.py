"""Worker: the serial consumer of a job table (extra `[sql]`).

Claims the oldest queued job (FOR UPDATE SKIP LOCKED; a poll, never LISTEN/NOTIFY, so it works
behind a transaction-pooling proxy), runs the registered handler with its own session, and OWNS
the lifecycle (finish / fail / cancel): the handler only does the work and reports progress.

SERIAL BY DESIGN. Heavy jobs are memory- and CPU-bound inside a capped container, so concurrency in
one worker would only thrash. Scale by running more workers (SKIP LOCKED makes that safe) and give
a second one a LANE (`kinds`) so a light kind never waits behind a heavy one.

WHAT EACH RUN GETS:
  * ONE unit per job (`Hooks.unit`), named by KIND (a series name; the id rides as an attribute),
    covering the handler AND the finalize, with `queue_wait_ms` (the row's `created_at` is ENQUEUE,
    and "waited 3s for a worker" and "ran for 3s" have different fixes) and `phase_ms`.
  * the execution trace stamped on the row (the enqueueing trace is a different question).
  * a heartbeat started by the caller's `beat` (a thread a CPU-bound handler cannot starve); if
    it cannot start, an event-loop ticker instead, and the unit says so, because a later "stalled"
    stamp on this job would otherwise be misread.
  * a failure stated on the unit and the span: the worker catches in order to finalize the row,
    so nothing escapes for either to observe. A cancel is NOT a failure.

THE STALL REAPER runs at startup and then every `reap_every_s` while idle: the startup sweep alone
cannot catch the orphan it exists for, because a deploy that recreates the worker leaves the job
it abandoned with a SECONDS-old heartbeat, which the fresh worker's one-shot sweep skips.

KNOWN RACE, not closed here: `finish` / `fail` are unconditional UPDATEs, so a handler that
outlives the stall line can stamp `succeeded` over a row the reaper already requeued.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time
from typing import TYPE_CHECKING, Any

from . import JobCanceled
from .heartbeat import HEARTBEAT_S, MEM_SAMPLE_S, STALL_S, Heartbeat, MemoryWatch, cgroup_mem

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from . import KindRegistry, Unit
    from .client import JobQueue

__all__ = ["Worker", "queue_wait_ms"]


def queue_wait_ms(created_at: object, *, now: dt.datetime | None = None) -> int | None:
    """Milliseconds a job sat queued before it was claimed (a naive `created_at` is UTC). None when
    unparseable: an absent number, never a fabricated zero that reads as "claimed instantly"."""
    if not created_at:
        return None
    try:
        queued = dt.datetime.fromisoformat(str(created_at))
    except ValueError:
        return None
    if queued.tzinfo is None:
        queued = queued.replace(tzinfo=dt.UTC)
    return max(0, int(((now or dt.datetime.now(dt.UTC)) - queued).total_seconds() * 1000))


async def _no_wait() -> None:
    return None


class Worker:
    """The serial claim-run-finalize loop over one `JobQueue`."""

    def __init__(
        self,
        queue: JobQueue,
        registry: KindRegistry,
        *,
        beat: Callable[[int, str], Heartbeat],
        kinds: list[str] | None = None,
        poll_s: float = 3.0,
        reap_every_s: float = 60.0,
        stall_s: int = STALL_S,
        ready: Callable[[], Awaitable[object]] = _no_wait,
        sample: Callable[[], tuple[int, int] | None] = cgroup_mem,
        heartbeat_s: float = HEARTBEAT_S,
        sample_s: float = MEM_SAMPLE_S,
    ) -> None:
        self.queue: JobQueue = queue
        self.registry: KindRegistry = registry
        self.kinds: list[str] | None = kinds
        self._beat, self._ready, self._sample = beat, ready, sample
        self.poll_s: float = poll_s
        self.reap_every_s: float = reap_every_s
        self.stall_s: int = stall_s
        self._heartbeat_s, self._sample_s = heartbeat_s, sample_s
        self._log = queue.hooks.log

    async def run(self, stop: asyncio.Event) -> None:
        """Wait for the database (`ready`), reap, then claim until `stop` is set."""
        self._log.info(
            "jobs_worker_start", worker=self.queue.worker_id, kinds=self.registry.kinds(), lane=self.kinds or "all"
        )
        await self._ready()
        await self.reap()
        next_reap = time.monotonic() + self.reap_every_s
        while not stop.is_set():
            try:
                worked = await self.claim_one()
            except Exception:
                self._log.exception("worker_loop_error")
                worked = False
            if not worked:
                if time.monotonic() >= next_reap:
                    await self.reap()
                    next_reap = time.monotonic() + self.reap_every_s
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self.poll_s)
        self._log.info("jobs_worker_stop")

    async def reap(self) -> dict[str, int] | None:
        """One stall sweep; logs `reaped_stalled_jobs` when it moved anything. Never raises."""
        try:
            out = await self.queue.reap_stalled(self.stall_s)
        except Exception:
            self._log.warning("reap_failed")
            return None
        if out["requeued"] or out["failed"]:
            self._log.warning("reaped_stalled_jobs", **out)
        return out

    async def claim_one(self) -> bool:
        """Claim and run one queued job. False when nothing was due (the caller then sleeps)."""
        q = self.queue
        async with q.sessions() as s:
            job = await q.store(s).claim_next(worker_id=q.worker_id, kinds=self.kinds)
            await s.commit()
        if not job:
            return False
        jid, kind = int(job.get("id") or 0), str(job.get("kind") or "unknown")
        table = q.table
        async with q.hooks.unit(kind, f"{table}:{jid}", {"job.id": jid, "job.kind": kind}) as w:
            w.note(queue_wait_ms=queue_wait_ms(job.get("created_at")))
            await self._stamp_exec_trace(jid)
            await q.eta.prime(jid, kind)
            try:
                await self.run_claimed(job, w)
            finally:
                # A job that FAILED half-way is exactly when the phase it died in matters, and the
                # accumulators must not leak their entries either way.
                q.eta.settle(jid, succeeded=False)  # a no-op after a success
                phase_ms = q.take_phase_ms(jid)
                if phase_ms:
                    w.note(phase_ms=phase_ms)
        return True

    async def _stamp_exec_trace(self, job_id: int) -> None:
        try:
            async with self.queue.sessions() as s:
                await self.queue.store(s).stamp_exec_trace(job_id)
                await s.commit()
        except Exception:
            self._log.warning("exec_trace_stamp_failed", job_id=job_id)

    async def run_claimed(self, job: dict[str, Any], w: Unit) -> None:
        """Run a claimed row's handler under a heartbeat and finalize the row by the outcome."""
        q, hooks = self.queue, self.queue.hooks
        jid, kind, args = int(job["id"]), str(job["kind"]), (job.get("args") or {})
        handler = self.registry.handler_for(kind)
        if handler is None:
            # A queued kind with no handler is a misconfiguration (or deploy skew), not an outcome.
            msg = f"no handler registered for kind={kind}"
            hooks.on_failure(msg, "no_handler")
            w.fail(msg)
            await q.fail(jid, error=msg)
            self._log.warning("job_no_handler", id=jid, kind=kind)
            return
        self._log.info("job_claimed", id=jid, kind=kind)
        beat: Heartbeat | asyncio.Task[None]
        try:
            beat = self._beat(jid, kind)
        except Exception:
            self._log.exception(
                "heartbeat_thread_start_failed",
                id=jid,
                kind=kind,
                note="falling back to the event-loop ticker -- a CPU-bound handler can still starve it, "
                "which surfaces as 'stalled: no heartbeat'",
            )
            w.note(**{"heartbeat.mode": "asyncio-ticker (thread start failed)"})
            beat = asyncio.create_task(self._ticker(jid, kind))
        try:
            async with q.sessions() as s:  # the handler's own long-lived work session
                result = await handler(s, args, jid)
            await q.finish(jid, result=result if isinstance(result, dict) else None)
            self._log.info("job_done", id=jid, kind=kind)
        except JobCanceled:
            w.cancelled()
            await q.cancel(jid)
            self._log.info("job_canceled", id=jid, kind=kind)
        except Exception as exc:
            hooks.on_failure(exc, None)
            w.fail(str(exc))
            self._log.exception("job_failed", id=jid, kind=kind)
            await q.fail(jid, error=str(exc))
        finally:
            if isinstance(beat, asyncio.Task):
                beat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await beat
            else:
                await asyncio.to_thread(beat.stop)  # join() blocks: off the loop
                if beat.died or beat.write_failures:
                    w.note(**{"heartbeat.write_failures": beat.write_failures, "heartbeat.thread_died": beat.died})

    async def _ticker(self, job_id: int, kind: str) -> None:
        """The fallback: beat from the event loop (starvable by a CPU-bound handler, which is why it
        is the fallback), with the same memory watch as the thread."""
        watch = MemoryWatch(job_id, kind, self._log, sample=self._sample)
        since_beat = 0.0
        while True:
            await asyncio.sleep(self._sample_s)
            since_beat += self._sample_s
            watch.tick()
            if since_beat < self._heartbeat_s:
                continue
            since_beat = 0.0
            try:
                async with self.queue.sessions() as s:
                    await self.queue.store(s).heartbeat(job_id, peak_rss_bytes=watch.peak)
                    await s.commit()
            except Exception:
                self._log.warning("heartbeat_tick_failed", id=job_id)
