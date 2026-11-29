"""The life of a promoted candidate: the rules it dies by, its health read, retirement and rotation.

A candidate promoted on a replay is then watched on its forward record against rules committed when
it was promoted, never edited after (rules chosen after the record would fit the record):

- `DeathRules`, `envelope`: the three rules and the drawdown envelope derived from the candidate's
  own replay, with floors where it has none.
- `health`: the forward record read against the rules: `unmeasured`, `healthy`, `review`, `breach`
  (or `could_not_run`).
- `retire`: whether a candidate being compared against an incumbent should stop: a hard loss floor,
  an SPRT that accepted "no edge", or a truncated SPRT still leaning null.
- `pick_challengers`: which candidates fill the free slots, from a replay ranking only.

THE THREE RULES of `health`, breach first, in this order (the first to reach breach names the read):

1. `cusum`: Page's one-sided CUSUM of the shortfall below the EXPECTED mean
   (`honesty_stats.sequential.cusum_below`); breach above `cusum_h`.
2. `psr_floor`: PSR(0) below `psr_threshold` for `psr_persist` consecutive observations of its
   expanding window (`honesty_stats.sharpe.psr_persistence`); breach once persisted, review before.
3. `dd_envelope`: the current drawdown as a fraction of the envelope (`honesty_stats.basic.drawdown`):
   review at 1, breach at `dd_pause_frac`; time under water beyond its envelope is review, never a
   breach alone.

The statistics are honesty-stats'; what is here is the rule set and its precedence. Every comparison
is at full precision.

Invariants:
    - Pure: no clock, no I/O.
    - No observations is `unmeasured`, never `healthy`: absence of evidence is not health.
    - A non-finite observation or an inconsistent count is `could_not_run`, never a verdict.
    - `pick_challengers` reads a replay ranking only: the forward record never feeds selection.
"""

from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from honesty_stats.basic import drawdown
from honesty_stats.sequential import Sprt, cusum_below, sprt
from honesty_stats.sharpe import psr_persistence

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

#: The health read of a forward record against its rules.
HealthState = Literal["unmeasured", "healthy", "review", "breach", "could_not_run"]
#: The rule a health read names.
HealthRule = Literal["cusum", "psr_floor", "dd_envelope"]
#: What `retire` concludes.
RetireOutcome = Literal["retire", "keep", "could_not_run"]
#: The rule a retirement names.
RetireRule = Literal["drawdown_floor", "sprt_futility", "sprt_truncated"]


def _positive(name: str, value: float) -> None:
    if not (math.isfinite(value) and value > 0.0):
        raise ValueError(f"{name} must be finite and > 0, got {value}")


@dataclass(frozen=True)
class DeathRules:
    """The rules a forward record is held to (module docstring), committed at promotion.

    Attributes:
        cusum_h: The CUSUM's decision interval: breach above it.
        cusum_k: The CUSUM's allowance, in standard deviations.
        psr_threshold: The PSR(0) floor.
        psr_persist: Consecutive observations below the floor that make a breach.
        dd_envelope: The drawdown the record may reach before review, in the outcomes' units.
        tuw_envelope: The fraction of observations under water beyond which the read is review.
        dd_pause_frac: The multiple of `dd_envelope` at which the drawdown is a breach.

    Raises:
        ValueError: A rule that is not finite, `cusum_h`, `dd_envelope` or `tuw_envelope` not
            positive, `cusum_k` negative, `psr_threshold` outside (0, 1), `psr_persist < 1`, or
            `dd_pause_frac < 1` (the breach would come before the review).
    """

    cusum_h: float
    cusum_k: float
    psr_threshold: float
    psr_persist: int
    dd_envelope: float
    tuw_envelope: float
    dd_pause_frac: float

    def __post_init__(self) -> None:
        """Refuse a rule set that cannot be read (see the class's Raises)."""
        for name in ("cusum_h", "dd_envelope", "tuw_envelope"):
            _positive(name, getattr(self, name))
        if not (math.isfinite(self.cusum_k) and self.cusum_k >= 0.0):
            raise ValueError(f"cusum_k must be finite and >= 0, got {self.cusum_k}")
        if not 0.0 < self.psr_threshold < 1.0:
            raise ValueError(f"psr_threshold must be in (0, 1), got {self.psr_threshold}")
        if isinstance(self.psr_persist, bool) or not hasattr(self.psr_persist, "__index__"):
            raise ValueError(f"psr_persist must be an int >= 1, got {self.psr_persist!r}")
        if operator.index(self.psr_persist) < 1:
            raise ValueError(f"psr_persist must be an int >= 1, got {self.psr_persist!r}")
        object.__setattr__(self, "psr_persist", operator.index(self.psr_persist))
        if not (math.isfinite(self.dd_pause_frac) and self.dd_pause_frac >= 1.0):
            raise ValueError(f"dd_pause_frac must be finite and >= 1, got {self.dd_pause_frac}")


def envelope(
    max_dd: float | None,
    tuw_frac: float | None,
    *,
    dd_floor: float,
    tuw_mult: float,
    tuw_min: float,
    tuw_max: float,
    tuw_default: float,
) -> tuple[float, float]:
    """Return `(dd_envelope, tuw_envelope)` from a replay's own drawdown path, with floors.

    The drawdown envelope is the replay's deepest drawdown, never below `dd_floor` (a replay with no
    drawdown still grants that much room). The time-under-water envelope is `tuw_mult` times the
    replay's (recovery takes a multiple of the fall), clamped to `[tuw_min, tuw_max]`.

    Args:
        max_dd: The replay's deepest drawdown; None (or not finite) when there is no replay.
        tuw_frac: The replay's fraction of time under water; None (or not finite) likewise.
        dd_floor: The least drawdown envelope, more than 0.
        tuw_mult: The multiple of the replay's time under water.
        tuw_min: The least time-under-water envelope.
        tuw_max: The most time-under-water envelope.
        tuw_default: The time-under-water envelope with no replay.

    Returns:
        The two envelopes.

    Raises:
        ValueError: `dd_floor` or `tuw_mult` not positive and finite, or the time-under-water bounds
            not `0 < tuw_min <= tuw_default <= tuw_max <= 1`.
    """
    _positive("dd_floor", dd_floor)
    _positive("tuw_mult", tuw_mult)
    if not (0.0 < tuw_min <= tuw_default <= tuw_max <= 1.0):
        raise ValueError(f"need 0 < tuw_min <= tuw_default <= tuw_max <= 1, got {tuw_min}, {tuw_default}, {tuw_max}")
    dd = max(max_dd, dd_floor) if max_dd is not None and math.isfinite(max_dd) else dd_floor
    if tuw_frac is None or not math.isfinite(tuw_frac):
        return dd, tuw_default
    return dd, min(tuw_max, max(tuw_min, tuw_mult * tuw_frac))


@dataclass(frozen=True)
class Health:
    """One forward record read against its rules.

    Attributes:
        state: `unmeasured` (no observations), `healthy`, `review`, `breach`, or `could_not_run`.
        rule: The rule that named the state; None for `healthy`, `unmeasured` and `could_not_run`.
        cusum: The CUSUM statistic; None when there was no positive `sigma`.
        psr: PSR(0) of the whole record; None below 3 observations or with no spread.
        psr_run: Trailing observations whose expanding-window PSR sat below the floor; None when
            unknown.
        dd_frac: The current drawdown over `dd_envelope`; None with no observations.
        tuw_frac: The fraction of observations under water; None with no observations.
        n: Observations read.
        reason: One line saying why.
    """

    state: HealthState
    rule: HealthRule | None
    cusum: float | None
    psr: float | None
    psr_run: int | None
    dd_frac: float | None
    tuw_frac: float | None
    n: int
    reason: str


def health(returns: Sequence[float], rules: DeathRules, *, expected: float, sigma: float | None) -> Health:
    """Read a forward record against its rules (precedence in the module docstring).

    Args:
        returns: The forward outcomes, in time order.
        rules: The rules committed at promotion.
        expected: The mean expected under no decay, the CUSUM's target; not finite leaves the CUSUM
            unmeasured (the other two rules still read).
        sigma: The standard deviation the CUSUM standardises by; None, 0 or not finite leaves the
            CUSUM unmeasured likewise.

    Returns:
        The read. Never raises for a record: a non-finite observation is `could_not_run`.
    """
    n = len(returns)
    if not all(map(math.isfinite, returns)):
        return Health("could_not_run", None, None, None, None, None, None, n, "a non-finite observation")
    measurable = sigma is not None and sigma > 0 and math.isfinite(expected)
    cusum = cusum_below(returns, expected, sigma, rules.cusum_k) if measurable and sigma is not None else None
    psr0, run = psr_persistence(returns, rules.psr_threshold)
    path = drawdown(returns)
    if path is None:
        return Health("unmeasured", None, cusum, psr0, run, None, None, 0, "no observations")
    dd_frac = path.current_dd / rules.dd_envelope
    below_floor = psr0 is not None and psr0 < rules.psr_threshold
    ladder: list[tuple[bool, HealthState, HealthRule, str]] = [
        (cusum is not None and cusum > rules.cusum_h, "breach", "cusum", f"cusum {cusum} > h {rules.cusum_h:g}"),
        (
            below_floor and run is not None and run >= rules.psr_persist,
            "breach",
            "psr_floor",
            f"PSR below {rules.psr_threshold:g} for {run} observations",
        ),
        (dd_frac >= rules.dd_pause_frac, "breach", "dd_envelope", f"drawdown {dd_frac:.4g}x the envelope"),
        (below_floor, "review", "psr_floor", f"PSR {psr0} below {rules.psr_threshold:g}, not yet persisted"),
        (
            dd_frac >= 1.0 or path.tuw_frac > rules.tuw_envelope,
            "review",
            "dd_envelope",
            "at the drawdown or time-under-water envelope",
        ),
    ]
    stats = (cusum, psr0, run, dd_frac, path.tuw_frac, n)
    for fired, state, rule, reason in ladder:
        if fired:
            return Health(state, rule, *stats, reason)
    return Health("healthy", None, *stats, "no rule reached review")


@dataclass(frozen=True)
class Retirement:
    """Whether a compared candidate should stop.

    Attributes:
        outcome: `retire`, `keep`, or `could_not_run` (inconsistent counts or a non-finite mean).
        rule: The rule that retired it; None otherwise.
        sprt: The SPRT on its paired outcomes; None when it could not run.
        reason: One line saying why.
    """

    outcome: RetireOutcome
    rule: RetireRule | None
    sprt: Sprt | None
    reason: str


def retire(
    paired: int,
    won: int,
    mean_return: float | None,
    *,
    floor: float,
    p1: float,
    alpha: float,
    beta: float,
    min_n: int,
    truncate_at: int,
    p0: float = 0.5,
) -> Retirement:
    """Decide whether a candidate compared pairwise against an incumbent retires.

    Checked in order: the loss floor first (a candidate whose cumulative return `mean_return *
    paired` is at or below `floor` retires whatever the test still hopes), then the SPRT on wins
    against losses accepting H0 (`sprt_futility`), then truncation: at `truncate_at` comparisons a
    test still undecided and leaning null (`llr < 0`) retires (`sprt_truncated`), so a candidate with
    no edge cannot hold its slot indefinitely. A streak of losses is NOT a rule: a candidate
    identical to the incumbent loses half its comparisons and trips any streak eventually.

    Args:
        paired: Comparisons so far.
        won: Comparisons the candidate won.
        mean_return: Its mean return per comparison; None skips the floor.
        floor: The cumulative-return floor.
        p1: The SPRT's alternative win rate.
        alpha: The SPRT's chance of accepting H1 under H0.
        beta: The SPRT's chance of accepting H0 under H1.
        min_n: Below this many comparisons the SPRT decides nothing.
        truncate_at: The comparisons at which an undecided test leaning null retires.
        p0: The SPRT's null win rate.

    Returns:
        The decision. `could_not_run` for `won` outside `[0, paired]` or a non-finite `mean_return`.

    Raises:
        TypeError: A count that is not an integer (a bool included).
        ValueError: A `floor` that is not finite, or SPRT parameters `honesty_stats.sequential.sprt`
            refuses.
    """
    if isinstance(paired, bool) or isinstance(won, bool):
        raise TypeError("paired and won must be integers, not bools")
    if not math.isfinite(floor):
        raise ValueError(f"floor must be finite, got {floor}")
    if not 0 <= won <= paired or (mean_return is not None and not math.isfinite(mean_return)):
        return Retirement(
            "could_not_run", None, None, f"inconsistent record: won {won} of {paired}, mean {mean_return}"
        )
    test = sprt(won, paired - won, p1=p1, p0=p0, alpha=alpha, beta=beta, min_n=min_n)
    cum = mean_return * paired if mean_return is not None else None
    if cum is not None and cum <= floor:
        return Retirement("retire", "drawdown_floor", test, f"cumulative return {cum:g} <= floor {floor:g}")
    if test.decision == "accept_h0":
        reason = f"SPRT accepted no edge after {paired} comparisons (won {won}, llr {test.llr:.2f})"
        return Retirement("retire", "sprt_futility", test, reason)
    if test.decision == "continue" and paired >= truncate_at and test.llr < 0:
        reason = f"SPRT still leaning null after {paired} comparisons (llr {test.llr:.2f}), truncated"
        return Retirement("retire", "sprt_truncated", test, reason)
    return Retirement("keep", None, test, f"{test.decision}: llr {test.llr:.2f} after {paired} comparisons (won {won})")


def pick_challengers(
    winner: object, ranking: Sequence[object], *, cap_free: int, eligible: Callable[[str], bool]
) -> list[tuple[str, int]]:
    """Return up to `cap_free` `(name, rank)` pairs to arm: the replay's winner first, then its ranking.

    SELECTION READS THE REPLAY ONLY: this takes a replay's winner and ranking and nothing else, so a
    forward record cannot feed re-selection (the confirmation window stays disjoint from selection).

    Args:
        winner: The replay's winner; skipped unless it is a string `eligible` accepts.
        ranking: The replay's runners-up, best first; entries that are not eligible strings, or
            repeat one already picked, are skipped.
        cap_free: The free slots.
        eligible: Whether a name may be armed (the incumbent itself, say, may not).

    Returns:
        The picks, ranked from 1; empty when `cap_free <= 0`.
    """
    out: list[tuple[str, int]] = []
    if cap_free <= 0:
        return out
    for name in (winner, *ranking):
        if len(out) >= cap_free:
            break
        if isinstance(name, str) and eligible(name) and all(name != picked for picked, _ in out):
            out.append((name, len(out) + 1))
    return out


__all__ = [
    "DeathRules",
    "Health",
    "HealthRule",
    "HealthState",
    "RetireOutcome",
    "RetireRule",
    "Retirement",
    "envelope",
    "health",
    "pick_challengers",
    "retire",
]
