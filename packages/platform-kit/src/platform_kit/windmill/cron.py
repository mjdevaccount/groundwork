"""How often a six-field Windmill cron fires, and whether the shed retry needs `no_flow_overlap` on it.

A schedule that fires more often than a step's retry window can stack one retrying run per beat
(every 2 minutes under a 31-minute retry is 15 runs). Windmill's `no_flow_overlap` makes a beat that
finds a run of the same schedule still going end as a success that names it, so `needs_no_overlap`
is true exactly when the cadence is shorter than the window. A slower schedule keeps overlap
allowed: there a hung run would silently block every later beat, for nothing.

The `[windmill]` extra (croniter).
"""

from __future__ import annotations

import datetime as dt
import itertools

from croniter import croniter

from .shed import SHED_WINDOW_S

#: A Monday, so a weekday cron sees a full week from it.
_MONDAY = dt.datetime(2026, 1, 5)  # noqa: DTZ001 -- a cron's beats are wall-clock, zone-free
_MAX_BEATS = 5000


def min_gap_s(cron: str, *, days: int = 7) -> float | None:
    """The shortest gap between two beats of a six-field Windmill cron (SECONDS first) over `days`.
    None for a cron that fires at most once in that span. A literal seconds field is dropped first:
    it shifts every beat alike, and croniter's six-field mode refuses `7` (Sunday) in the weekday
    field, which its five-field mode and Windmill both take."""
    sec, _, rest = cron.strip().partition(" ")
    it = croniter(rest, _MONDAY) if sec.isdigit() else croniter(cron, _MONDAY, second_at_beginning=True)
    end = _MONDAY + dt.timedelta(days=days)
    beats: list[dt.datetime] = []
    while len(beats) < _MAX_BEATS:
        t = it.get_next(dt.datetime)
        if t >= end:
            break
        beats.append(t)
    gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(beats)]
    return min(gaps) if gaps else None


def needs_no_overlap(cron: str, *, window_s: float = SHED_WINDOW_S) -> bool:
    """True when `cron` fires more often than `window_s` (the shed retry's, by default)."""
    gap = min_gap_s(cron)
    return gap is not None and gap < window_s
