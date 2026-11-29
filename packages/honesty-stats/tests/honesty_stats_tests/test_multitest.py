"""multitest and agreement: false-discovery control and labeller agreement."""

from __future__ import annotations

import math
import random
from typing import Literal

import numpy as np
from scipy.stats import false_discovery_control

from honesty_stats import agreement, multitest

_METHODS: tuple[tuple[Literal["bh", "by"], bool], ...] = (("bh", False), ("by", True))


class TestBhFdr:
    def test_an_empty_family_has_no_survivor(self) -> None:
        assert multitest.bh_fdr([]) == []
        assert multitest.bh_fdr([None, None]) == [False, False]

    def test_plain_bh_on_a_textbook_family(self) -> None:
        # m = 4, alpha = 0.10: bars 0.025, 0.05, 0.075, 0.10 -> the step-up keeps ranks 1..3.
        assert multitest.bh_fdr([0.01, 0.04, 0.07, 0.5], 0.10, dependent=False) == [True, True, True, False]

    def test_by_is_never_looser_than_bh(self) -> None:
        rng = random.Random(7)
        for _ in range(500):
            ps: list[float | None] = [rng.random() ** 3 for _ in range(rng.randint(1, 12))]
            by, bh = multitest.bh_fdr(ps), multitest.bh_fdr(ps, dependent=False)
            assert all(b <= h for b, h in zip(by, bh, strict=True))

    def test_a_none_never_passes_nor_loosens_the_bar(self) -> None:
        with_none = multitest.bh_fdr([0.01, None, 0.04], 0.10, dependent=False)
        without = multitest.bh_fdr([0.01, 0.04], 0.10, dependent=False)
        assert with_none == [without[0], False, without[1]]

    def test_the_mask_is_in_input_order(self) -> None:
        assert multitest.bh_fdr([0.9, 0.0001], 0.05) == [False, True]

    def test_it_agrees_with_scipy_away_from_the_threshold(self) -> None:
        """scipy's adjusted p-values are the oracle wherever no p sits on the float boundary."""
        rng = random.Random(11)
        checked = 0
        for _ in range(400):
            ps = [rng.random() ** 4 for _ in range(rng.randint(1, 30))]
            for method, dependent in _METHODS:
                adjusted = false_discovery_control(np.asarray(ps), method=method)
                if np.any(np.abs(adjusted - 0.10) < 1e-9):
                    continue
                assert multitest.bh_fdr(ps, 0.10, dependent=dependent) == [bool(a <= 0.10) for a in adjusted]
                checked += 1
        assert checked > 700


def _table(a: int, b: int, c: int, d: int) -> list[tuple[str, str]]:
    """A 2x2 table as pairs: rows the first labeller (yes, no), columns the second."""
    return [("yes", "yes")] * a + [("yes", "no")] * b + [("no", "yes")] * c + [("no", "no")] * d


def test_agreement_is_undefined_under_two_pairs() -> None:
    assert agreement.cohen_kappa([("yes", "yes")]) is None
    assert agreement.gwet_ac1([]) is None
    assert agreement.cohen_kappa(_table(4, 0, 0, 0)) is None  # both one-sided on the same answer


def test_kappa_and_ac1_values() -> None:
    assert agreement.cohen_kappa(_table(5, 0, 0, 5)) == 1.0
    assert agreement.cohen_kappa(_table(8, 2, 3, 7)) == (0.75 - 0.5) / 0.5
    ac1 = agreement.gwet_ac1(_table(18, 1, 1, 0))  # one answer dominates: kappa degenerates, AC1 stays high
    kappa = agreement.cohen_kappa(_table(18, 1, 1, 0))
    assert ac1 is not None and kappa is not None and ac1 > 0.8 > kappa


def test_kappa_ci_matches_statsmodels_fleiss_cohen_everitt() -> None:
    # Reference values: statsmodels.stats.inter_rater.cohens_kappa (kappa_low, kappa_upp).
    for table, low, high in (
        ((8, 2, 3, 7), 0.122357, 0.877643),
        ((11, 3, 1, 5), 0.196013, 0.934422),
        ((20, 5, 10, 15), 0.151092, 0.648908),
    ):
        got = agreement.kappa_ci(_table(*table))
        assert got is not None
        assert abs(got[0] - low) < 1e-5 and abs(got[1] - high) < 1e-5


def test_kappa_ci_is_none_where_kappa_is_and_clipped_to_minus_one_one() -> None:
    assert agreement.kappa_ci([("yes", "yes")]) is None
    assert agreement.kappa_ci(_table(5, 0, 0, 0)) is None
    low, high = agreement.kappa_ci(_table(3, 0, 0, 3)) or (0.0, 0.0)
    assert -1.0 <= low <= high <= 1.0 and high == 1.0


class TestQvalues:
    def test_matches_scipy_over_the_tested_hypotheses_and_keeps_none(self) -> None:
        p: list[float | None] = [0.01, None, 0.04, 0.03, None, 0.2]
        real = [0.01, 0.04, 0.03, 0.2]
        for method, dependent in _METHODS:
            want = false_discovery_control(real, method=method).tolist()
            got = multitest.qvalues(p, dependent=dependent)
            assert got[1] is None
            assert got[4] is None
            assert [q for q in got if q is not None] == want

    def test_an_untested_family_is_all_none(self) -> None:
        assert multitest.qvalues([]) == []
        assert multitest.qvalues([None]) == [None]


class TestExpectedMaxZ:
    def test_one_trial_has_no_selection(self) -> None:
        assert multitest.expected_max_z(1) == 0.0
        assert multitest.expected_max_z(0) == 0.0

    def test_a_fractional_count_is_not_floored(self) -> None:
        # an effective count (trials.effective_trials) is fractional; flooring it under-corrects
        assert multitest.expected_max_z(1.9) > 0.0
        assert multitest.expected_max_z(2) < multitest.expected_max_z(2.5) < multitest.expected_max_z(3)
        assert multitest.expected_max_z(1.0001) == 0.0  # the approximation's negative tail, floored
        assert math.isnan(multitest.expected_max_z(float("nan")))
        assert multitest.expected_max_z(float("inf")) == math.inf

    def test_grows_with_trials_and_tracks_the_simulated_maximum(self) -> None:
        assert multitest.expected_max_z(1000) > multitest.expected_max_z(10) > 0.0
        rng = np.random.default_rng(3)
        sim = float(rng.standard_normal((4000, 50)).max(axis=1).mean())
        assert abs(multitest.expected_max_z(50) - sim) < 0.05
