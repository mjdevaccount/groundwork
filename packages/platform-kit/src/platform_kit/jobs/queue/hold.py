"""A held consumer is maintenance, not a stalled queue. Stdlib only, pure, in place.

A queue whose CONSUMER the operator has held (a budget dial, a daily quota) is not stalled: it is
doing what it was told. Judged on depth and age alone it reads `down` and pages on a declared hold.
These two rules re-label a health surface's queue rows, given which consumer category drains each
queue (`consumers`: queue name -> category; a queue absent from it is judged on its own numbers).

A row is a dict with `name`, `status`, `reason` (`stalled` / `backlog` are the depth and age
verdicts these rules may soften), `depth`, `oldest_age_s` and `dead_letter`. Both rules refuse an
`ok` row and a row with dead letters: a poisoned payload is a failure whatever the dial says, and
`reason` alone cannot be trusted to say so (a rollup may assign it by priority, so a held queue with
dead letters can still read `stalled`). The count is what gets checked.

Run `apply_held` FIRST, then `apply_catching_up`, which only touches rows the first left alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["CATCHUP_FRESH_S", "HELD_WARN_S", "apply_catching_up", "apply_held"]

#: A hold that outlives a daily budget reset is a dial set below the flow: the queue will never
#: catch up, and that IS a warn, one that says why rather than "stalled".
HELD_WARN_S = 30 * 60 * 60
#: A hold LIFTS with the backlog still there, and draining it takes minutes: in that window the
#: hold rule no longer applies and the queue's own numbers say `down`. The only evidence that
#: separates catching up from stalled is whether the consumer is RUNNING, so this window is short
#: and measured from the consumer's newest run, never from the queue's own age.
CATCHUP_FRESH_S = 10 * 60

_SOFTENABLE = ("stalled", "backlog")


def _eligible(q: Mapping[str, Any]) -> bool:
    return q["status"] != "ok" and int(q.get("dead_letter") or 0) == 0 and q.get("reason") in _SOFTENABLE


def apply_held(
    queues: list[dict[str, Any]],
    held: Mapping[str, str],
    consumers: Mapping[str, str],
    *,
    warn_after_s: int = HELD_WARN_S,
) -> None:
    """Re-label a stalled/backlogged queue whose consumer category is held (`held`: category ->
    reason). Under `warn_after_s` it is `maintenance` with the hold's own reason; past it, `warn`,
    in words that name no cause this rule did not check. Sets `held` on the row so an idle signal
    can skip it: a held queue's depth is work the system was told NOT to do."""
    for q in queues:
        cat = consumers.get(q["name"])
        why = held.get(cat) if cat else None
        if not why or not _eligible(q):
            continue
        age = int(q.get("oldest_age_s") or 0)
        q["held"] = why
        if age >= warn_after_s:
            q["status"] = "warn"
            q["reason"] = f"held {age // 3600}h: {why} — the hold has outlived the daily reset"
        else:
            q["status"] = "maintenance"
            q["reason"] = f"held: {why}"


def apply_catching_up(
    queues: list[dict[str, Any]],
    ran_s: Mapping[str, float],
    consumers: Mapping[str, str],
    *,
    fresh_s: int = CATCHUP_FRESH_S,
    warn_after_s: int = HELD_WARN_S,
) -> None:
    """Re-label a backlogged queue whose consumer is DEMONSTRABLY RUNNING (`ran_s`: category ->
    seconds since its newest run) as `maintenance`, "catching up". A held row is already excluded:
    `apply_held` rewrote its `reason`. A backlog older than `warn_after_s` is not a catch-up even
    with a live consumer, and a consumer quiet for `fresh_s` falls back to the row's own verdict."""
    for q in queues:
        cat = consumers.get(q["name"])
        since = ran_s.get(cat) if cat else None
        if since is None or not _eligible(q):
            continue
        if since > fresh_s or int(q.get("oldest_age_s") or 0) >= warn_after_s:
            continue
        q["catching_up"] = True
        q["status"] = "maintenance"
        q["reason"] = f"catching up: {q.get('depth')} left, consumer ran {int(since)}s ago"
