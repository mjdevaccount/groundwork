"""Was a sampled window WHOLE, or a fragment that looks like a quiet one?

A capture lane that polls on a fixed cadence and dies at midday leaves a plausible-looking LOW
count, not a gap: averaged into a study as if it were a whole window, the fragment is not even a
random sample of it, it is one contiguous stretch. A count ratio alone cannot see that. `50/195`
and `128/195` are both "below the floor" and are different failures (one died partway, the other
started late), and neither is `331/195` (a different cadence). The first and last sample times
plus the expected count turn one number into a verdict.

A pure classifier: no I/O, no clock. Every input is passed in, so a live window and a backfilled
one grade identically. The caller supplies `expected` from its own calendar (a shortened window
expects fewer samples, a closed one none); a flat constant would read every short window truncated.

The verdicts, worst first:

- `unknown`: nothing can be said (no expected count, or no samples at all). A window with zero
  samples is not "complete with zero activity", and a window never graded is not "fine"; unknown
  is never usable.
- `truncated`: samples exist, but the head or tail is missing by more than `truncation_min`.
- `overrun`: materially MORE samples than expected; sampled on another cadence, so not comparable
  even though nothing is missing.
- `sparse`: spans the window, with interior holes: coverage below `complete_min_coverage`, or one
  interior gap longer than `interior_gap_min` (a window can hold 90% of its samples and still be
  blind for forty consecutive minutes).
- `complete`: full span, full count. The only verdict `is_usable` accepts.

`reasons` carries every rule that fired, so collapsing to one verdict never loses the detail.

Invariants:
    - Pure, standard library only. All timestamps share one timezone; mixing naive and aware
      raises (`TypeError`) rather than producing a nonsense offset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt

UNKNOWN = "unknown"
TRUNCATED = "truncated"
OVERRUN = "overrun"
SPARSE = "sparse"
COMPLETE = "complete"

#: Every verdict `classify` returns (a consumer that stores it can hold a constraint to this set).
VERDICTS: tuple[str, ...] = (COMPLETE, SPARSE, TRUNCATED, OVERRUN, UNKNOWN)

#: Minutes of missing head or tail that make a window a fragment.
TRUNCATION_MIN = 15.0
#: Minutes of ONE interior gap that make a window sparse whatever its count.
INTERIOR_GAP_MIN = 15.0
#: Coverage below this ratio is sparse.
COMPLETE_MIN_COVERAGE = 0.90
#: Coverage above this ratio was sampled on another cadence (overrun).
OVERRUN_MAX_COVERAGE = 1.25


@dataclass(frozen=True)
class WindowCoverage:
    """The graded shape of one sampled window.

    Attributes:
        verdict: One of `VERDICTS`.
        coverage_pct: `actual / expected`, rounded to 4 places; None when unknown (0.0 for zero
            samples against a known expectation).
        head_missing_min: Minutes from the window's open to the first sample; None when unknown.
        tail_missing_min: Minutes from the last sample to the window's close; None when unknown.
        reasons: Every rule that fired, in the order checked.
    """

    verdict: str
    coverage_pct: float | None
    head_missing_min: float | None
    tail_missing_min: float | None
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def usable(self) -> bool:
        """Whether the window may be used as whole (`is_usable` of the verdict)."""
        return is_usable(self.verdict)


def is_usable(verdict: str | None) -> bool:
    """Return whether a stored verdict may be spent as a whole window: ONLY an explicit `complete`.

    Fail-closed: a None verdict (never graded, outside the retained history, never sampled) is
    unknown, and unknown is never usable.

    Args:
        verdict: A verdict as `classify` returned it, or None.

    Returns:
        True for `complete`, False otherwise.
    """
    return verdict == COMPLETE


def _minutes(a: dt.datetime, b: dt.datetime) -> float:
    return (b - a).total_seconds() / 60.0


def classify(
    *,
    expected: int | None,
    actual: int | None,
    first_ts: dt.datetime | None,
    last_ts: dt.datetime | None,
    window_open: dt.datetime | None,
    window_close: dt.datetime | None,
    max_gap_min: float | None = None,
    truncation_min: float = TRUNCATION_MIN,
    interior_gap_min: float = INTERIOR_GAP_MIN,
    complete_min_coverage: float = COMPLETE_MIN_COVERAGE,
    overrun_max_coverage: float = OVERRUN_MAX_COVERAGE,
) -> WindowCoverage:
    """Grade one window's samples.

    Args:
        expected: The sample count the caller's calendar expects; None or 0 is unknown.
        actual: The samples captured inside the window; None when the count was not read.
        first_ts: The first sample's time, or None.
        last_ts: The last sample's time, or None.
        window_open: The window's open, or None (head not judged).
        window_close: The window's close, or None (tail not judged).
        max_gap_min: The longest interior gap between samples, in minutes, or None (not judged).
        truncation_min: Missing head or tail minutes above which the window is truncated.
        interior_gap_min: One interior gap's minutes above which the window is sparse.
        complete_min_coverage: The coverage ratio below which the window is sparse.
        overrun_max_coverage: The coverage ratio above which the window is an overrun.

    Returns:
        The verdict, the coverage, the missing head and tail, and every reason that fired.

    Raises:
        TypeError: The timestamps mix naive and timezone-aware values.
    """
    if not expected or actual is None:
        return WindowCoverage(
            UNKNOWN,
            None,
            None,
            None,
            ("no expected sample count" if not expected else "sample count not read",),
        )
    if actual <= 0 or first_ts is None or last_ts is None:
        # zero samples cannot tell "closed", "not in scope" and "the capture was dead" apart
        return WindowCoverage(UNKNOWN, 0.0 if actual == 0 else None, None, None, ("zero samples captured",))

    coverage = actual / expected
    head = _minutes(window_open, first_ts) if window_open is not None else None
    tail = _minutes(last_ts, window_close) if window_close is not None else None

    reasons: list[str] = []
    if head is not None and head > truncation_min:
        reasons.append(f"missing {head:.0f}m at the open")
    if tail is not None and tail > truncation_min:
        reasons.append(f"missing {tail:.0f}m at the close")
    truncated = bool(reasons)
    if coverage > overrun_max_coverage:
        reasons.append(f"{actual} samples vs {expected} expected ({coverage:.0%} cadence)")
    elif coverage < complete_min_coverage:
        reasons.append(f"coverage {actual}/{expected}")
    holed = max_gap_min is not None and max_gap_min > interior_gap_min
    if holed:
        reasons.append(f"{max_gap_min:.0f}m interior gap")

    if truncated:
        verdict = TRUNCATED
    elif coverage > overrun_max_coverage:
        verdict = OVERRUN
    elif coverage < complete_min_coverage or holed:
        verdict = SPARSE
    else:
        verdict = COMPLETE
    return WindowCoverage(verdict, round(coverage, 4), head, tail, tuple(reasons))


__all__ = [
    "COMPLETE",
    "COMPLETE_MIN_COVERAGE",
    "INTERIOR_GAP_MIN",
    "OVERRUN",
    "OVERRUN_MAX_COVERAGE",
    "SPARSE",
    "TRUNCATED",
    "TRUNCATION_MIN",
    "UNKNOWN",
    "VERDICTS",
    "WindowCoverage",
    "classify",
    "is_usable",
]
