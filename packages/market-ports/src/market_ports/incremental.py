"""Incremental fetching against a store the consumer owns: plan the window, then check the overlap.

Pure functions, no I/O, the clock always passed in. The consumer's table is the cache: each run
asks the vendor only for what is new plus an OVERLAP of bars it already holds, and compares that
overlap with what is stored, so a restated history (a split, a late dividend, a vendor correction)
is DETECTED instead of silently overwritten or silently kept. What the consumer then does with a
verdict (rebase, log, refuse a thin re-fetch) is its own policy, not this module's.

- `plan_window` turns "the newest bar I hold" into the `[start, end)` to ask for, clamped to how
  far back the vendor serves that interval (`Fetcher.reach`, read with `reach_for`).
- `check_basis` compares stored and fetched closes over the overlap and returns one of four
  verdicts. `not_comparable` (nothing to compare) is a verdict, never a pass.
- `pending_actions` picks the corporate actions the store has not been proven re-based for, the
  `actions` argument `check_basis` expects.

    fetcher = provider.has[Capability.BARS_INTRADAY]
    window = plan_window(newest=cursor, now=now, overlap=dt.timedelta(days=1),
                         reach=reach_for(fetcher.reach, 3600))
    check = check_basis(stored=stored, fetched=fetched, actions=actions,
                        rel_tol=1e-5, abs_tol=Decimal("0.00015"))
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from market_ports.models import CorporateAction

__all__ = [
    "BasisCheck",
    "FetchWindow",
    "Key",
    "Reach",
    "Verdict",
    "check_basis",
    "pending_actions",
    "plan_window",
    "reach_for",
]

#: One stored or fetched bar: (canonical symbol, `ts_event`).
type Key = tuple[str, dt.datetime]

#: How far back a fetcher serves: one span for every interval, a span per `interval_s`, or None
#: (no limit; an interval missing from a mapping also means no limit).
type Reach = Mapping[int, dt.timedelta] | dt.timedelta | None

#: What an overlap comparison found.
type Verdict = Literal["consistent", "corporate_action", "drift", "not_comparable"]


@dataclass(frozen=True, slots=True)
class FetchWindow:
    """The half-open `[start, end)` to ask the vendor for.

    Attributes:
        start: the first instant wanted; None = from the vendor's earliest (a full fetch with no
            reach limit).
        end: the first instant NOT wanted (the planning clock).
        clamped: the vendor's reach cut the start the caller wanted; bars the consumer holds from
            before `start` cannot be re-checked or re-based from this vendor.
        full: a full re-fetch (no stored bar, or the caller asked for one), not an increment.
    """

    start: dt.datetime | None
    end: dt.datetime
    clamped: bool
    full: bool


def _aware(name: str, value: dt.datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"`{name}` must be timezone-aware")


def reach_for(reach: Reach, interval_s: int) -> dt.timedelta | None:
    """The reach that applies to one interval: `Fetcher.reach` resolved for `interval_s`."""
    if reach is None or isinstance(reach, dt.timedelta):
        return reach
    return reach.get(interval_s)


def plan_window(
    *,
    newest: dt.datetime | None,
    now: dt.datetime,
    overlap: dt.timedelta,
    reach: dt.timedelta | None,
    full: bool = False,
) -> FetchWindow:
    """The window for one incremental run.

    - No stored bar (`newest` None), or `full`: a full re-fetch. Its start is None when the vendor
      has no reach limit, else the reach floor `now - reach` with `clamped=True` (the vendor
      cannot serve from the beginning).
    - Otherwise `start = min(newest, now) - overlap`: the overlap re-asks bars already held, so
      the newest (perhaps still forming) bar and recent vendor revisions are re-read and compared.
      A start older than the reach floor is raised to it, `clamped=True`.

    `end` is always `now`; a `newest` in the future is treated as `now`.

    Raises:
        ValueError: a naive datetime, a negative overlap or a non-positive reach.
    """
    _aware("now", now)
    if newest is not None:
        _aware("newest", newest)
    if overlap < dt.timedelta(0):
        raise ValueError("`overlap` must not be negative")
    if reach is not None and reach <= dt.timedelta(0):
        raise ValueError("`reach` must be positive")
    floor = now - reach if reach is not None else None
    if newest is None or full:
        return FetchWindow(start=floor, end=now, clamped=floor is not None, full=True)
    start = min(newest, now) - overlap
    if floor is not None and start < floor:
        return FetchWindow(start=floor, end=now, clamped=True, full=False)
    return FetchWindow(start=start, end=now, clamped=False, full=False)


@dataclass(frozen=True, slots=True)
class BasisCheck:
    """The verdict on one overlap.

    Attributes:
        verdict: `corporate_action` (an action explains a basis change: rebase), `drift` (stored
            and fetched disagree with no action to explain it: rebase), `not_comparable` (no bar
            in both: NOT a pass), or `consistent`.
        compared: bars present in both, after the newest-bar skip.
        drifted: of those, how many disagree beyond tolerance.
        max_rel_drift: the largest `|fetched - stored| / |stored|` among them (`inf` for a stored
            0 against a nonzero fetch); None when `compared` is 0.
    """

    verdict: Verdict
    compared: int
    drifted: int
    max_rel_drift: float | None

    @property
    def rebase(self) -> bool:
        """Whether the verdict calls for re-basing the stored series."""
        return self.verdict in ("corporate_action", "drift")


def _newest_per_symbol(keys: Sequence[Key]) -> set[Key]:
    newest: dict[str, dt.datetime] = {}
    for symbol, ts in keys:
        if symbol not in newest or ts > newest[symbol]:
            newest[symbol] = ts
    return set(newest.items())


def _explains(action: CorporateAction, stored: Mapping[Key, Decimal]) -> bool:
    """An action is a basis change for the store when a stored bar of its symbol predates its ex-date."""
    return any(sym == action.symbol and ts.date() < action.ex_date for sym, ts in stored)


def pending_actions(
    actions: Sequence[CorporateAction], *, basis_asof: dt.date | None, window_start: dt.datetime | None
) -> list[CorporateAction]:
    """The actions the stored series has NOT been proven re-based for, in their given order.

    With a recorded basis date (the day of the consumer's last re-base), every action with an
    ex-date ON or after it. ON, not only after: a re-base on day D may have re-fetched before the
    vendor posted D's action, so it stays pending one more run. That costs at most one extra,
    idempotent re-base (which records a later basis date and retires the action) instead of
    leaving the step to a full backstop. With no basis date yet, only the actions inside the
    fetched window (ex-date on or after `window_start`'s date); with no window start either (a
    full fetch from the vendor's earliest), none: a full fetch replaces the history it covers.

    Args:
        actions: the corporate actions the vendor reports for the symbol.
        basis_asof: the date the stored series was last re-based or proven consistent; None when
            the consumer has never recorded one.
        window_start: the planned window's start (`FetchWindow.start`).
    """
    if basis_asof is not None:
        return [a for a in actions if a.ex_date >= basis_asof]
    if window_start is None:
        return []
    _aware("window_start", window_start)
    return [a for a in actions if a.ex_date >= window_start.date()]


def check_basis(
    *,
    stored: Mapping[Key, Decimal],
    fetched: Mapping[Key, Decimal],
    actions: Sequence[CorporateAction],
    rel_tol: float,
    abs_tol: Decimal,
    skip_newest: bool = True,
) -> BasisCheck:
    """Compare stored and freshly fetched closes over an overlap.

    Args:
        stored: close per key as the consumer holds it (over the window, or any superset).
        fetched: close per key as the vendor just returned it.
        actions: the corporate actions the consumer has not yet applied to its store (it filters
            them, e.g. by ex-date after its last consistent basis). One whose symbol has a stored
            bar before its ex-date means the store is on an older basis: `corporate_action`, even
            when the overlap itself shows no drift (a dividend posted after its ex-date left the
            overlap).
        rel_tol: a close drifts when `|fetched - stored| > max(rel_tol * |stored|, abs_tol)`.
        abs_tol: the absolute floor, at least the consumer's storage tick (rounding ties differ
            between languages and databases by one tick).
        skip_newest: leave out each symbol's newest stored bar: it may have been stored while
            still forming, and its revision is what the overlap exists to pick up.

    Precedence: `corporate_action`, then `not_comparable`, then `drift`, then `consistent`.

    Raises:
        ValueError: a negative tolerance.
    """
    if rel_tol < 0 or abs_tol < 0:
        raise ValueError("tolerances must not be negative")
    skip = _newest_per_symbol(list(stored)) if skip_newest else set()
    keys = [k for k in stored if k in fetched and k not in skip]
    drifted = 0
    worst: float | None = None
    for key in keys:
        s, f = stored[key], fetched[key]
        diff = abs(f - s)
        rel = float(diff / abs(s)) if s else (0.0 if diff == 0 else math.inf)
        worst = rel if worst is None else max(worst, rel)
        if diff > max(Decimal(repr(rel_tol)) * abs(s), abs_tol):
            drifted += 1
    if any(_explains(a, stored) for a in actions):
        verdict: Verdict = "corporate_action"
    elif not keys:
        verdict = "not_comparable"
    elif drifted:
        verdict = "drift"
    else:
        verdict = "consistent"
    return BasisCheck(verdict=verdict, compared=len(keys), drifted=drifted, max_rel_drift=worst)
