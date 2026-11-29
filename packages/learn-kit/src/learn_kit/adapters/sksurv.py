"""Harrell's concordance of a discrete-time hazard fit, on scikit-survival (extra `[sksurv]`).

`concordance` scores a `learn_kit.hazard` fit on spells it was not fitted on: each spell's risk is
its cumulative event probability by a reference time, `1 - survival(fit, at, group)`, and
`sksurv.metrics.concordance_index_censored` counts the comparable pairs the risk orders correctly.
Ties in risk score one half, so a fit that cannot tell spells apart (flat, or one group) scores 0.5.

A pair is comparable when the earlier spell ended in the event and the later one ran longer, or was
censored at the same time (Harrell's convention: a spell censored at an event's time is taken to
have outlived it). Two events at the same time are not compared.

Checked before choosing: lifelines' `utils.concordance_index` follows the same pair convention (a
seeded cross-run at the move, 3,000 cases with integer durations and so many tied times: no
difference), but every lifelines release, and its main branch, caps pandas below 3, so it cannot
install beside a consumer on pandas 3.

Invariants:
    - Never raises for a spell: fewer than two spells, no comparable pair, every spell censored, or
      a duration, the reference time or a risk that is not finite, is None, never a number.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from learn_kit._extras import extra
from learn_kit.hazard import survival

if TYPE_CHECKING:
    from collections.abc import Iterable

    from learn_kit.hazard import HazardFit, Spell

with extra("sksurv"):
    import numpy as np
    from sksurv.exceptions import NoComparablePairException
    from sksurv.metrics import concordance_index_censored


def concordance(model: HazardFit, spells: Iterable[Spell], *, at: float | None = None) -> float | None:
    """Return Harrell's C of `model` over `spells`.

    Args:
        model: The fit to score.
        spells: The held-out spells.
        at: The reference time each spell's risk is read at; `model.t_max` by default.

    Returns:
        C in [0, 1] (0.5 is no discrimination), or None for fewer than two spells, when no pair is
        comparable, or when a duration, the reference time or a risk is not finite.
    """
    ref = model.t_max if at is None else at
    rows = list(spells)
    durations = [float(s.duration) for s in rows]
    if len(rows) < 2 or not math.isfinite(ref) or not all(math.isfinite(d) for d in durations):
        return None
    risk = [1.0 - survival(model, ref, s.group) for s in rows]
    events = [bool(s.event) for s in rows]
    if not any(events) or not all(math.isfinite(r) for r in risk):
        return None
    try:
        # risks within 1e-8 of each other are ties (scikit-survival's `tied_tol`); 0/0 is no pairs
        with np.errstate(all="ignore"):
            c = float(
                concordance_index_censored(
                    np.asarray(events, dtype=bool), np.asarray(durations, dtype=float), np.asarray(risk, dtype=float)
                )[0]
            )
    except NoComparablePairException:
        return None
    return c if math.isfinite(c) else None


__all__ = ["concordance"]
