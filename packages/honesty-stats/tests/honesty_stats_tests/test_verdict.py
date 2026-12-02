from __future__ import annotations

import pytest

from honesty_stats.verdict import evidence_tier, family_verdict


def test_thin_data_is_insufficient_whatever_else_holds() -> None:
    assert evidence_tier(sufficient=False, gated=True, promoted=True, lower_bound_positive=True) == "insufficient"


def test_only_a_gate_that_promoted_reaches_promotable() -> None:
    assert evidence_tier(sufficient=True, gated=True, promoted=True, lower_bound_positive=False) == "promotable"
    assert evidence_tier(sufficient=True, gated=False, promoted=True, lower_bound_positive=True) == "interesting"
    assert evidence_tier(sufficient=True, gated=True, promoted=False, lower_bound_positive=True) == "interesting"


def test_the_default_is_no_edge() -> None:
    assert evidence_tier(sufficient=True, gated=True, promoted=False, lower_bound_positive=False) == "no_edge"


@pytest.mark.parametrize(
    ("promoted", "mean", "upper", "want"),
    [
        (True, 0.2, 0.4, "supported"),
        (True, 0.0, 0.4, "inconclusive"),
        (True, None, -0.1, "refuted"),
        (False, 0.2, 0.4, "inconclusive"),
        (False, -0.2, -0.1, "refuted"),
        (False, 0.05, 0.0, "inconclusive"),
        (False, None, None, "inconclusive"),
    ],
)
def test_family_verdict(promoted: bool, mean: float | None, upper: float | None, want: str) -> None:
    assert family_verdict(promoted=promoted, winner_mean=mean, winner_upper=upper) == want
