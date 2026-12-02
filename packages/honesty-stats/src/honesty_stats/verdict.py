"""What a graded result may be called: two fixed ladders, so a caller cannot promote by wording.

- `evidence_tier`: one quantitative answer is exactly one tier. `promotable` is reachable ONLY
  through a gate that ran and promoted; a positive lower bound on a single ungated slice is
  `interesting` (a hypothesis found by looking); otherwise `no_edge`, the default. Too little data is
  `insufficient`, before anything else.
- `family_verdict`: the verdict of a searched family on its winner: `supported` iff the gate promoted
  and the winner's mean is positive; `refuted` iff the winner's upper bound is below zero; otherwise
  `inconclusive`. An unknown mean or bound never supports or refutes.

Invariants:
    - Pure, standard library only.
    - Unknown is None and decides nothing.
"""

from __future__ import annotations

from typing import Literal

#: The tier of one graded answer, weakest claim first after `insufficient`.
Tier = Literal["insufficient", "no_edge", "interesting", "promotable"]

#: The verdict of a searched family.
FamilyVerdict = Literal["supported", "refuted", "inconclusive"]


def evidence_tier(*, sufficient: bool, gated: bool, promoted: bool, lower_bound_positive: bool) -> Tier:
    """Return the one tier an answer may claim.

    Args:
        sufficient: False when the data was too thin to grade (the answer is `insufficient`).
        gated: Whether an overfitting gate ran over the search behind the answer.
        promoted: Whether that gate promoted it; ignored when `gated` is False.
        lower_bound_positive: Whether the answer's lower confidence bound clears zero.

    Returns:
        `insufficient`, `promotable`, `interesting` or `no_edge`, checked in that order.
    """
    if not sufficient:
        return "insufficient"
    if gated and promoted:
        return "promotable"
    if lower_bound_positive:
        return "interesting"
    return "no_edge"


def family_verdict(*, promoted: bool, winner_mean: float | None, winner_upper: float | None) -> FamilyVerdict:
    """Return the verdict of a searched family on its winner.

    Args:
        promoted: Whether the family's gate promoted the winner.
        winner_mean: The winner's mean; None when unknown (counts as not positive).
        winner_upper: The winner's upper confidence bound; None when unknown (refutes nothing).

    Returns:
        `supported`, `refuted` or `inconclusive`, checked in that order.
    """
    if promoted and (winner_mean or 0.0) > 0:
        return "supported"
    if winner_upper is not None and winner_upper < 0:
        return "refuted"
    return "inconclusive"
