"""A job heartbeat a busy CPU cannot starve, and the memory watch that rides it. Stdlib only.

THE BUG THIS CLOSES. A heartbeat carried by the event loop (`await asyncio.sleep` in a task) is only
as reliable as the most inconsiderate handler: one that spends minutes in CPU-bound code without
awaiting never yields, the ticker never resumes, the row's `heartbeat_at` freezes and the stall
reaper requeues or fails a job that is running perfectly well. "Remember to thread your CPU work"
is not a mechanism. `Heartbeat` beats from its own OS thread, which holds no application code.

WHY A SYNCHRONOUS WRITER. The point is independence from the event loop, so the write cannot go
through an async session or `run_coroutine_threadsafe` (both need the loop to run). `DbapiWriter`
takes any DB-API 2 connection factory with the `pyformat` paramstyle (psycopg 3 with
`autocommit=True` is the intended one) and runs one short UPDATE per beat, guarded on
`status='running'`: it touches only its own row, which the handler's session does not hold, so it
cannot deadlock against the work it measures.

FAILURE IS ALWAYS TOWARD THE OLD BEHAVIOUR, never toward silence. A failed write is counted
(`write_failures`), logged, and the connection dropped so the next tick reconnects; the thread
keeps going. A thread that dies says so loudly and sets `died`. The worker reads both at stop and
puts them on the run's unit: the thread has no unit of its own, so that is how its trouble reaches
the timeline.

WHY THE MEMORY WATCH LIVES HERE. When a container is OOM-killed the evidence (the cgroup's peak, its
oom_kill counter) resets with the restart, so the replacement worker's reaper cannot recover the
cause: it stamps the symptom, "stalled: no heartbeat". The doomed process is the only place the
approach to the cap is observable, so the watch samples far more often than the beat writes (an
allocation can cross the cap inside one beat interval), logs `job_memory_pressure` on the rising
edge, and the beat carries the peak onto the row with GREATEST, the one write that outlives the kill.
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from platform_kit.sqlkit import qualified

from . import Hooks

if TYPE_CHECKING:
    from collections.abc import Callable

    from . import JobLog

__all__ = [
    "HEARTBEAT_S",
    "JOIN_TIMEOUT_S",
    "MEM_PRESSURE_PCT",
    "MEM_SAMPLE_S",
    "STALL_S",
    "DbapiWriter",
    "Heartbeat",
    "MemoryWatch",
    "Writer",
    "beat_statement",
    "cgroup_mem",
]

HEARTBEAT_S = 30.0
#: A job is stalled at 4x the heartbeat interval: long enough that a slow tick is never mistaken for
#: a death, short enough that an abandoned job returns to the queue within minutes. ONE line for
#: every reaper: a reaper with a shorter one would fail jobs the others still consider alive.
STALL_S = 120
MEM_SAMPLE_S = 5.0
MEM_PRESSURE_PCT = 0.85
#: How long `stop()` waits for the thread. It only ever sleeps a sample interval or runs one short
#: UPDATE; a thread wedged in the network must not hold the worker's next job hostage (and it is a
#: daemon thread, so it cannot prevent process exit either).
JOIN_TIMEOUT_S = 10.0

_CGROUP = Path("/sys/fs/cgroup")


def cgroup_mem(root: Path = _CGROUP) -> tuple[int, int] | None:
    """(current_bytes, limit_bytes) from a cgroup-v2 memory controller, or None when unreadable or
    uncapped (`max`): not containerized, or not cgroup v2."""
    try:
        current = int((root / "memory.current").read_text().strip())
        raw = (root / "memory.max").read_text().strip()
    except (OSError, ValueError):
        return None
    return (current, int(raw)) if raw != "max" else None


class MemoryWatch:
    """The peak and the rising-edge pressure warning for one job. Shared by the threaded beat and an
    event-loop fallback ticker, so the two can never disagree on when memory is tight."""

    def __init__(
        self,
        job_id: int,
        kind: str,
        log: JobLog,
        *,
        sample: Callable[[], tuple[int, int] | None] = cgroup_mem,
        pressure_pct: float = MEM_PRESSURE_PCT,
    ) -> None:
        self.job_id: int = job_id
        self.kind: str = kind
        self._log = log
        self._sample, self._pressure = sample, pressure_pct
        self.peak: int = 0
        self._warned = False

    def tick(self) -> None:
        """Sample once: raise the peak, warn on crossing `pressure_pct`, re-arm when it recedes."""
        mem = self._sample()
        if mem is None:
            return
        current, limit = mem
        self.peak = max(self.peak, current)
        pct = current / limit if limit else 0.0
        if pct >= self._pressure and not self._warned:
            self._warned = True
            self._log.warning(
                "job_memory_pressure",
                id=self.job_id,
                kind=self.kind,
                rss_gb=round(current / 2**30, 2),
                cap_gb=round(limit / 2**30, 2),
                pct=round(pct * 100, 1),
                note="approaching the container memory cap — an OOM kill here surfaces "
                "as 'stalled: no heartbeat', NOT as an error from this job",
            )
        elif pct < self._pressure:
            self._warned = False


class Writer(Protocol):
    """What the heartbeat needs from the database. A Protocol, so a test substitutes a list."""

    def beat(self, job_id: int, peak_rss_bytes: int) -> None: ...

    def close(self) -> None: ...


def beat_statement(table: str) -> str:
    """The beat's UPDATE in the `pyformat` paramstyle (`%(id)s`, `%(rss)s`), identical in effect to
    `JobStore.heartbeat`: GREATEST on the peak (a later, smaller reading must not erase the
    high-water mark that explains an OOM) and `rss > 0` (no cgroup to read leaves the column NULL,
    which keeps meaning "never sampled", not "sampled as nothing")."""
    t = qualified(table, "job table")
    return f"""
        UPDATE {t}
           SET heartbeat_at = now(), updated_at = now(),
               peak_rss_bytes = CASE WHEN %(rss)s > 0
                   THEN GREATEST(COALESCE(peak_rss_bytes, 0), %(rss)s)
                   ELSE peak_rss_bytes END
         WHERE id = %(id)s AND status = 'running'
    """


class DbapiWriter:
    """One short UPDATE per beat on a connection this writer owns; connects lazily, reconnects after
    a failure (a job can run for hours, and a connection that died in between must not take the rest
    of the beats with it). `connect` returns a DB-API connection with the `pyformat` paramstyle.

    EVERY BEAT COMMITS. Under autocommit that is a no-op; without it the first beat's UPDATE would
    hold the job row's lock in an idle transaction, so the handler's next progress write (or the
    finalize) waits on it forever, the beats stay invisible, and the reaper's SKIP LOCKED skips the
    row: a job stuck `running` that nothing reaps or reports."""

    def __init__(self, connect: Callable[[], Any], table: str) -> None:
        self._connect = connect
        self.sql: str = beat_statement(table)
        self._conn: Any = None

    def beat(self, job_id: int, peak_rss_bytes: int) -> None:
        """Write one beat."""
        if self._conn is None or getattr(self._conn, "closed", False):
            self._conn = self._connect()
        cur = self._conn.cursor()
        try:
            cur.execute(self.sql, {"id": int(job_id), "rss": int(peak_rss_bytes)})
        finally:
            cur.close()
        self._conn.commit()

    def close(self) -> None:
        """Drop the connection; the next beat reconnects. Closing a broken one is the normal path."""
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


class Heartbeat:
    """Beats for one job, on its own OS thread, until stopped."""

    def __init__(
        self,
        job_id: int,
        kind: str,
        *,
        writer: Writer,
        hooks: Hooks | None = None,
        sample: Callable[[], tuple[int, int] | None] = cgroup_mem,
        heartbeat_s: float = HEARTBEAT_S,
        sample_s: float = MEM_SAMPLE_S,
        join_timeout_s: float = JOIN_TIMEOUT_S,
    ) -> None:
        self.job_id: int = job_id
        self.kind: str = kind
        self._writer = writer
        self._log = (hooks or Hooks()).log
        self.memory: MemoryWatch = MemoryWatch(job_id, kind, self._log, sample=sample)
        self._heartbeat_s, self._sample_s, self._join_s = heartbeat_s, sample_s, join_timeout_s
        self.beats: int = 0
        #: read by the worker at stop() and put on the run's unit (the thread has none of its own)
        self.write_failures: int = 0
        self.died: bool = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"heartbeat-{job_id}", daemon=True)

    @property
    def peak(self) -> int:
        """The highest memory reading so far (bytes; 0 = never sampled)."""
        return self.memory.peak

    def start(self) -> Heartbeat:
        """Start the thread; returns self."""
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop and join (bounded), then close the writer. Blocking: call it from a thread."""
        self._stop.set()
        self._thread.join(timeout=self._join_s)
        if self._thread.is_alive():
            # A beat that outlives its job could touch a row a later attempt owns; the
            # status='running' guard makes that harmless, and this line makes it visible.
            self._log.warning("heartbeat_thread_would_not_stop", id=self.job_id, kind=self.kind)
        self._writer.close()

    def _run(self) -> None:
        since_beat = 0.0
        try:
            while not self._stop.wait(self._sample_s):
                since_beat += self._sample_s
                try:
                    self.memory.tick()
                except Exception:  # a sampling error must never cost the heartbeat
                    self._log.warning("heartbeat_sample_failed", id=self.job_id)
                if since_beat < self._heartbeat_s:
                    continue
                since_beat = 0.0
                try:
                    self._writer.beat(self.job_id, self.memory.peak)
                    self.beats += 1
                except Exception:
                    # Do NOT stop: the reaper acts on a stale heartbeat, so giving up here is how
                    # a healthy job dies. Drop the connection; the next tick reconnects.
                    self.write_failures += 1
                    self._log.warning("heartbeat_tick_failed", id=self.job_id)
                    self._writer.close()
        except BaseException:
            # The one outcome that must not pass quietly: a dead beater leaves the job looking
            # stalled, and the reaper will act on that. Nothing to re-raise into at a thread's top.
            self.died = True
            self._log.exception(
                "heartbeat_thread_died",
                id=self.job_id,
                kind=self.kind,
                note="this job will be reaped as 'stalled: no heartbeat' although it is still running",
            )
