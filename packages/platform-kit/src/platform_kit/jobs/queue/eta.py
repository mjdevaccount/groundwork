"""A per-step ETA for a running job, or None; the tracker that publishes it; the verdict on it. Stdlib.

WHY NOT `elapsed * (total - step) / step`. Steps are nothing like equal: a job whose step counter
is a PASS index can spend 95% of its run in two passes, so a linear ETA from the counter is wrong
by a large factor, and a reader cannot tell a fabricated number from a measured one. This model is
built from what each step actually cost before.

THE OBSERVATIONS are the per-label phase totals of prior SUCCESSFUL runs of the same kind,
{progress label: ms} (`client.JobQueue.take_phase_ms` produces them). One raw label is one
OCCURRENCE of a step (`chunk 9 (63 sess)`, `enrich (1100/4275)`), so labels stay raw at the writer
and are normalized HERE (`step_key`): normalizing at the writer would merge `chunk 1..N` into one
key and throw away the occurrence count the per-occurrence rate is made of.

THE ESTIMATE = remainder of the CURRENT step + the steps not yet reached:

  * current step, COUNTER-DRIVEN (the step counter advanced inside this step key): remaining
    occurrences = (total - step) / units-per-occurrence measured in THIS run, times the
    historical median ms per occurrence. Sizes that vary run to run come from the counter.
  * current step, NOT counter-driven: the historical median of this step's whole-run duration,
    minus what it has already spent in this run.
  * steps not yet reached = historical step keys present in at least half the prior runs and not
    seen in this run, at their median whole-run duration (no order needed: a key already banked
    this run is behind us; an unseen one is ahead).

NONE, NEVER ZERO, when: fewer than `min_runs` prior runs; the current step key was never seen; or
the current step has already outrun its history. "Unknown" is not "almost done".

WHAT FAILS SILENTLY, AND WHERE IT LANDS. A model never built publishes nothing (the column stays
NULL; a failed history read calls the `degraded` hook). A model publishing WRONG numbers is caught
by measurement: at a successful finish `EtaTracker.note_success` notes `eta_err = {n,
median_abs_pct, published}` on the run's unit, and `judge` turns a window of those into a verdict.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from statistics import median
from typing import Any

from platform_kit.watch.spec import Probe, Status

from . import Hooks

__all__ = [
    "MIN_RUNS",
    "EtaModel",
    "EtaTracker",
    "PhaseState",
    "RunState",
    "StepStats",
    "build_model",
    "eta_seconds",
    "judge",
    "realized_error",
    "remaining_ms",
    "step_key",
]

#: Prior successful runs of a kind needed before any ETA is published.
MIN_RUNS = 5

#: (current label, monotonic start of that label, banked ms per label): the phase clock's entry
PhaseState = tuple[str | None, float, dict[str, int]]

_PAREN = re.compile(r"\([^)]*\)")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_FRACTION = re.compile(r"\b\d+\s*/\s*\d+\b")
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_SPACE = re.compile(r"\s+")


def step_key(label: str) -> str:
    """The stable step name inside a data-dependent progress label.

    `anchors: mining 2026-10-02` -> `anchors` (the prefix before the first ':');
    `enrich (1100/4275)` -> `enrich`; `chunk 9 (63 sess)` -> `chunk`; `fold 3/6` -> `fold`;
    `loaded 53374 moments` -> `loaded moments`. A label that is ALL variable part keeps its raw
    text: an unseen key yields no ETA, where an empty key would pool unrelated steps together.
    """
    raw = (label or "").strip()
    if ":" in raw:
        head = raw.split(":", 1)[0].strip()
        if head:
            return head
    s = _PAREN.sub(" ", raw)
    s = _DATE.sub(" ", s)
    s = _FRACTION.sub(" ", s)
    s = _NUMBER.sub(" ", s)
    s = _SPACE.sub(" ", s).strip()
    return s or raw


@dataclass(frozen=True)
class StepStats:
    """One step key's history."""

    per_occ_ms: float  # median ms of ONE occurrence (one raw label), pooled over prior runs
    per_run_ms: float  # median total ms of the step in a run that had it
    runs: int  # prior runs in which the step appeared


@dataclass(frozen=True)
class EtaModel:
    """Per-step statistics over `n_runs` prior runs."""

    n_runs: int
    steps: Mapping[str, StepStats]


def build_model(runs: Iterable[Mapping[str, float | None]], *, min_runs: int = MIN_RUNS) -> EtaModel | None:
    """Per-step statistics over prior runs' phase totals. None below `min_runs` usable runs."""
    occ: dict[str, list[float]] = {}
    per_run: dict[str, list[float]] = {}
    n = 0
    for phase_ms in runs:
        if not phase_ms:
            continue
        n += 1
        totals: dict[str, float] = {}
        for label, ms in phase_ms.items():
            if ms is None:
                continue
            k = step_key(label)
            occ.setdefault(k, []).append(float(ms))
            totals[k] = totals.get(k, 0.0) + float(ms)
        for k, v in totals.items():
            per_run.setdefault(k, []).append(v)
    if n < min_runs:
        return None
    return EtaModel(
        n_runs=n,
        steps={
            k: StepStats(per_occ_ms=median(occ[k]), per_run_ms=median(per_run[k]), runs=len(per_run[k]))
            for k in per_run
        },
    )


@dataclass(frozen=True)
class RunState:
    """Where THIS run is. `banked` = ms per raw label already closed; `key_first_step` /
    `key_occurrences` = the step counter when the current step key began, and how many distinct
    labels of that key this run has shown, the current one included."""

    banked: Mapping[str, int]
    current_label: str
    current_elapsed_ms: float
    step: int
    total: int | None
    key_first_step: int
    key_occurrences: int


def remaining_ms(model: EtaModel, run: RunState) -> float | None:
    """Expected ms until the job finishes, or None when the model cannot say."""
    key = step_key(run.current_label)
    cur = model.steps.get(key)
    if cur is None:
        return None
    banked_keys: dict[str, float] = {}
    for label, ms in run.banked.items():
        k = step_key(label)
        banked_keys[k] = banked_keys.get(k, 0.0) + float(ms)
    advanced = run.step - run.key_first_step
    if run.total and run.key_occurrences >= 2 and advanced > 0 and run.total >= run.step:
        units_per_occ = advanced / (run.key_occurrences - 1)
        left = (run.total - run.step) / units_per_occ * cur.per_occ_ms - run.current_elapsed_ms
    else:
        spent = banked_keys.get(key, 0.0) + run.current_elapsed_ms
        left = cur.per_run_ms - spent
    if left <= 0:
        return None
    ahead = sum(
        s.per_run_ms for k, s in model.steps.items() if k != key and k not in banked_keys and 2 * s.runs >= model.n_runs
    )
    return left + ahead


def eta_seconds(model: EtaModel | None, run: RunState) -> int | None:
    """Whole seconds, rounded UP so a real remainder under a second is never published as 0
    (which every reader would take as "done")."""
    if model is None:
        return None
    ms = remaining_ms(model, run)
    return None if ms is None else math.ceil(ms / 1000.0)


def realized_error(samples: Iterable[tuple[float, int]], finished_at: float) -> dict[str, float] | None:
    """The published ETAs judged against the finish: `samples` = (monotonic publish time, eta s).
    Each sample's truth is `finished_at - t`; error = |eta - truth| / truth, in percent. Samples in
    the final second are skipped (truth ~0 makes any ratio meaningless). None when none is judgeable."""
    errs: list[float] = []
    for t, eta in samples:
        truth = finished_at - t
        if truth < 1.0:
            continue
        errs.append(abs(eta - truth) / truth * 100.0)
    if not errs:
        return None
    return {"n": len(errs), "median_abs_pct": round(median(errs), 1)}


def _no_history(kind: str) -> Awaitable[Iterable[Mapping[str, float | None]]]:
    async def none() -> Iterable[Mapping[str, float | None]]:
        return []

    return none()


class EtaTracker:
    """The process-local state around the model, one job on one worker.

    prime(job_id, kind)    at claim: ONE history read -> a model, or nothing
    observe(...)           per checkpoint: a dict lookup and arithmetic, no I/O; the ETA or None
    note_success(job_id)   at a successful finish: the realized error, noted on the current unit
    settle(job_id, ...)    drops the state (the worker's `finally`), so nothing leaks
    """

    def __init__(
        self,
        history: Callable[[str], Awaitable[Iterable[Mapping[str, float | None]]]] = _no_history,
        *,
        hooks: Hooks | None = None,
        min_runs: int = MIN_RUNS,
        max_samples: int = 2000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._history, self._hooks, self._min_runs = history, hooks or Hooks(), min_runs
        self._max_samples, self._clock = max_samples, clock
        self._models: dict[int, EtaModel] = {}
        #: {job_id: [step_key, step counter when that key began, occurrences of it, last raw label]}
        self._cursor: dict[int, list[Any]] = {}
        #: {job_id: [(monotonic publish time, eta_seconds), ...]}: one per label change, bounded
        self._samples: dict[int, list[tuple[float, int]]] = {}

    async def prime(self, job_id: int, kind: str) -> bool:
        """Build this job's model from its kind's history. True when an ETA can be published.
        Never raises: an ETA is decoration on a job and must not fail it."""
        if job_id <= 0:
            return False
        try:
            history = await self._history(kind)
        except Exception:
            self._hooks.log.warning("job_eta_prime_failed", job_id=job_id, kind=kind)
            self._hooks.degraded("job_eta: phase history read failed; no ETA published")
            return False
        model = build_model(history, min_runs=self._min_runs)
        if model is None:
            return False
        self._models[job_id] = model
        return True

    def observe(self, job_id: int, *, step: int, total: int | None, state: PhaseState | None) -> int | None:
        """The ETA to publish with this checkpoint, or None. `state` is the phase clock's entry."""
        model = self._models.get(job_id)
        if model is None or state is None:
            return None
        label, started, banked = state
        if label is None:
            return None
        now = self._clock()
        cur = self._cursor.get(job_id)
        changed = False
        if cur is None or cur[3] != label:
            changed = True
            key = step_key(label)
            if cur is not None and cur[0] == key:
                cur[1:] = [cur[1], cur[2] + 1, label]
            else:
                cur = [key, step, 1, label]
                self._cursor[job_id] = cur
        eta = eta_seconds(
            model,
            RunState(
                banked=banked,
                current_label=label,
                current_elapsed_ms=(now - started) * 1000.0,
                step=step,
                total=total,
                key_first_step=cur[1],
                key_occurrences=cur[2],
            ),
        )
        if eta is not None and changed:
            samples = self._samples.setdefault(job_id, [])
            if len(samples) < self._max_samples:
                samples.append((now, eta))
        return eta

    def settle(self, job_id: int, *, succeeded: bool) -> dict[str, float] | None:
        """Drop the job's state; on success, the realized error of what it published. A failed or
        canceled job has no true "remaining", so it is never judged."""
        self._models.pop(job_id, None)
        self._cursor.pop(job_id, None)
        samples = self._samples.pop(job_id, None)
        if not succeeded or not samples:
            return None
        err = realized_error(samples, self._clock())
        if err is None:
            return None
        return {**err, "published": len(samples)}

    def note_success(self, job_id: int) -> None:
        """At a SUCCESSFUL finish: judge what was published and note `eta_err` on the current unit."""
        err = self.settle(job_id, succeeded=True)
        if err is not None and (w := self._hooks.current_unit()) is not None:
            w.note(eta_err=err)


def judge(
    summary: Mapping[str, Any],
    *,
    window_days: int = 14,
    max_median_abs_pct: float = 50.0,
    min_runs: int = MIN_RUNS,
    advice: str = "the per-step model is misleading -- read eta_err by job name",
) -> Probe:
    """The verdict on published ETAs over a window: `summary` = {"runs": judged runs,
    "median_abs_pct": the median of their per-run median error, or None}.

    DOWN past `max_median_abs_pct` (the ETA misleads); INSUFFICIENT under `min_runs` (never pages).
    `advice` ends the DOWN sentence (where to look). What this cannot see is an ETA never published
    at all: that is a never-non-NULL column check."""
    runs, med = int(summary.get("runs") or 0), summary.get("median_abs_pct")
    m = {"runs": runs, "median_abs_pct": med, "window_days": window_days}
    if runs < min_runs or med is None:
        return Probe(Status.INSUFFICIENT, f"{runs} job run(s) with a judged ETA in {window_days}d (< {min_runs})", m)
    if med > max_median_abs_pct:
        return Probe(
            Status.DOWN,
            f"published job ETAs are off by a median {med:.0f}% over {runs} runs in {window_days}d "
            f"(limit {max_median_abs_pct:.0f}%): {advice}",
            m,
        )
    return Probe(Status.OK, f"job ETAs off by a median {med:.0f}% over {runs} runs in {window_days}d", m)
