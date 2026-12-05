"""Judge a window of work-list verdicts: the probe side of `sqlkit.worklist_*` (standard library).

`sqlkit.worklist_check` writes one verdict per grading pass: `jammed`, `filling`, or `healthy` (the
healthy word is written too, so ABSENCE keeps one meaning). This turns a window of them into one
`Probe`, so a consumer's watchdog maps counts to a status instead of re-deciding the ladder:

    judge(counts, unhealthy, window="24h") -> Probe

    any jammed            DOWN          a full scan graded nothing: the backlog cannot drain alone
    any filling           WARN          residue holds half the cap: the head is silting up
    no verdict of ANY kind INSUFFICIENT  no pass reached the check: the plane is silent, not clean
    otherwise             OK

`counts` is verdict word -> passes in the window (a GROUP BY, which no LIMIT can truncate, so the
STATE rides on it); `unhealthy` is the rows that supply names for the detail line, each with a
`worklist` (or `name`) and a `status`. A count of 0 and a missing key read the same. A failed read
is the caller's: it must answer UNKNOWN, never call this with nothing (that reads as silence).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from platform_kit.sqlkit import WORKLIST_FILLING, WORKLIST_HEALTHY, WORKLIST_JAMMED
from platform_kit.watch.spec import Probe, Status

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = ["judge"]


def _names(rows: list[Mapping[str, Any]], status: str) -> str:
    return ", ".join(sorted({str(r.get("worklist") or r.get("name")) for r in rows if r.get("status") == status}))


def judge(
    counts: Mapping[str, int | None], unhealthy: Iterable[Mapping[str, Any]] = (), *, window: str = "24h"
) -> Probe:
    """One probe from a window's verdict counts; see the module docstring for the ladder."""
    n_jammed = int(counts.get(WORKLIST_JAMMED) or 0)
    n_filling = int(counts.get(WORKLIST_FILLING) or 0)
    n_healthy = int(counts.get(WORKLIST_HEALTHY) or 0)
    metrics = {"jammed": n_jammed, "filling": n_filling, "healthy": n_healthy}
    rows = list(unhealthy)
    if n_jammed:
        return Probe(
            Status.DOWN,
            f"{n_jammed} jammed work-list pass(es) in {window}: {_names(rows, WORKLIST_JAMMED)} -- a full "
            "scan that graded nothing, so the backlog cannot drain on its own",
            metrics,
        )
    if n_filling:
        return Probe(
            Status.WARN,
            f"{n_filling} filling work-list pass(es) in {window}: {_names(rows, WORKLIST_FILLING)}",
            metrics,
        )
    if not any(int(v or 0) for v in counts.values()):
        return Probe(
            Status.INSUFFICIENT,
            f"no work-list verdicts of ANY kind in {window} -- healthy passes write one too, so the "
            "grading plane is silent, not clean",
            metrics,
        )
    return Probe(Status.OK, f"{n_healthy} healthy work-list pass(es), none jammed or filling in {window}", metrics)
