"""lifecycle: a decaying record breaches, a healthy one does not; absence is not health."""

from __future__ import annotations

import dataclasses
import math
import random
from typing import Any, ClassVar

import pytest

from learn_kit import lifecycle as lc

RULES = lc.DeathRules(
    cusum_h=5.0, cusum_k=0.5, psr_threshold=0.5, psr_persist=20, dd_envelope=4.0, tuw_envelope=0.75, dd_pause_frac=1.5
)
SPRT: dict[str, Any] = {"floor": -6.0, "p1": 0.6, "alpha": 0.1, "beta": 0.1, "min_n": 8, "truncate_at": 40}


class TestDeathRules:
    @pytest.mark.parametrize(
        "change",
        [
            {"cusum_h": 0.0},
            {"dd_envelope": math.nan},
            {"tuw_envelope": -1.0},
            {"cusum_k": -0.1},
            {"psr_threshold": 1.0},
            {"psr_persist": 0},
            {"psr_persist": True},
            {"psr_persist": 2.0},
            {"dd_pause_frac": 0.9},
        ],
    )
    def test_refuses_an_unreadable_rule_set(self, change: dict[str, Any]) -> None:
        with pytest.raises(ValueError, match="must be"):
            dataclasses.replace(RULES, **change)


class TestEnvelope:
    BOUNDS: ClassVar[dict[str, float]] = {
        "dd_floor": 1.0,
        "tuw_mult": 3.0,
        "tuw_min": 0.5,
        "tuw_max": 0.9,
        "tuw_default": 0.75,
    }

    def test_derives_from_the_replay_with_floors(self) -> None:
        assert lc.envelope(2.5, 0.2, **self.BOUNDS) == pytest.approx((2.5, 0.6))
        assert lc.envelope(0.3, 0.05, **self.BOUNDS) == (1.0, 0.5)
        assert lc.envelope(3.0, 0.5, **self.BOUNDS) == (3.0, 0.9)

    def test_no_replay_takes_the_defaults(self) -> None:
        assert lc.envelope(None, None, **self.BOUNDS) == (1.0, 0.75)
        assert lc.envelope(math.nan, math.inf, **self.BOUNDS) == (1.0, 0.75)

    @pytest.mark.parametrize(
        "change",
        [
            {"dd_floor": 0.0},
            {"tuw_min": 0.95},
            {"tuw_default": 0.1},
            {"tuw_max": 1.2},
            {"tuw_mult": math.nan},
            {"tuw_mult": -1.0},
        ],
    )
    def test_refuses_bad_bounds(self, change: dict[str, float]) -> None:
        with pytest.raises(ValueError, match=r"must be|need"):
            lc.envelope(1.0, 0.1, **{**self.BOUNDS, **change})


class TestHealth:
    def test_no_observations_is_unmeasured_not_healthy(self) -> None:
        got = lc.health([], RULES, expected=0.1, sigma=1.0)
        assert (got.state, got.rule, got.n, got.dd_frac, got.psr) == ("unmeasured", None, 0, None, None)
        assert got.cusum == 0.0

    def test_non_finite_is_could_not_run(self) -> None:
        assert lc.health([0.1, math.nan], RULES, expected=0.0, sigma=1.0).state == "could_not_run"
        unknown_target = lc.health([0.1, -0.2, 0.3], RULES, expected=math.inf, sigma=1.0)
        assert (unknown_target.state, unknown_target.cusum) == ("healthy", None)

    def test_a_healthy_record_is_healthy(self) -> None:
        rng = random.Random(7)
        got = lc.health([rng.gauss(0.4, 1.0) for _ in range(60)], RULES, expected=0.2, sigma=1.0)
        assert (got.state, got.rule) == ("healthy", None)
        assert got.psr is not None
        assert got.psr > 0.5

    def test_a_decaying_record_breaches_on_cusum(self) -> None:
        got = lc.health([-1.0] * 12, RULES, expected=0.5, sigma=1.0)
        assert (got.state, got.rule) == ("breach", "cusum")
        assert got.cusum == pytest.approx(12.0)

    def test_persisted_psr_floor_breaches(self) -> None:
        rng = random.Random(3)
        xs = [rng.gauss(-0.3, 1.0) for _ in range(40)]
        rules = dataclasses.replace(RULES, dd_envelope=1e6, psr_persist=10)
        got = lc.health(xs, rules, expected=0.0, sigma=None)
        assert (got.state, got.rule, got.cusum) == ("breach", "psr_floor", None)
        assert got.psr_run is not None
        assert got.psr_run >= 10

    def test_unpersisted_psr_floor_is_review(self) -> None:
        xs = [0.3, -0.5, 0.2, -0.4, 0.1, -0.3]
        got = lc.health(xs, dataclasses.replace(RULES, dd_envelope=10.0), expected=0.0, sigma=None)
        assert (got.state, got.rule) == ("review", "psr_floor")

    def test_drawdown_breach_and_review(self) -> None:
        breach = lc.health([1.0, -7.0], RULES, expected=0.0, sigma=None)
        assert (breach.state, breach.rule, breach.dd_frac) == ("breach", "dd_envelope", 1.75)
        review = lc.health([1.0, 2.0, 3.0, -4.0], RULES, expected=0.0, sigma=None)
        assert (review.state, review.rule, review.dd_frac) == ("review", "dd_envelope", 1.0)

    def test_time_under_water_alone_is_review_never_breach(self) -> None:
        xs = [1.0] + [-0.01] * 9
        got = lc.health(xs, dataclasses.replace(RULES, tuw_envelope=0.5), expected=0.0, sigma=0.0)
        assert (got.state, got.rule, got.tuw_frac, got.cusum) == ("review", "dd_envelope", 0.9, None)


class TestRetire:
    def test_the_floor_retires_first_even_undecided(self) -> None:
        got = lc.retire(10, 6, -0.7, **SPRT)
        assert (got.outcome, got.rule) == ("retire", "drawdown_floor")
        assert got.reason == "cumulative return -7 <= floor -6"
        assert got.sprt is not None
        assert got.sprt.decision == "continue"

    def test_sprt_futility(self) -> None:
        got = lc.retire(12, 1, None, **SPRT)
        assert (got.outcome, got.rule) == ("retire", "sprt_futility")
        assert got.reason.startswith("SPRT accepted no edge after 12 comparisons (won 1, llr ")

    def test_truncated_when_still_leaning_null(self) -> None:
        got = lc.retire(40, 19, 0.0, **SPRT)
        assert (got.outcome, got.rule) == ("retire", "sprt_truncated")
        assert "truncated" in got.reason
        assert lc.retire(39, 19, 0.0, **SPRT).outcome == "keep"

    def test_keep_reports_the_test(self) -> None:
        got = lc.retire(30, 25, 0.2, **SPRT)
        assert (got.outcome, got.rule) == ("keep", None)
        assert got.reason.startswith("accept_h1: llr ")

    @pytest.mark.parametrize(("paired", "won", "mean"), [(5, 6, 0.0), (5, -1, 0.0), (5, 2, math.nan)])
    def test_inconsistent_record_could_not_run(self, paired: int, won: int, mean: float) -> None:
        got = lc.retire(paired, won, mean, **SPRT)
        assert (got.outcome, got.rule, got.sprt) == ("could_not_run", None, None)


class TestPrecedenceAndBoundaries:
    def test_cusum_names_a_record_that_also_breaches_the_psr_floor(self) -> None:
        rules = dataclasses.replace(RULES, psr_persist=3, dd_envelope=1e6)
        got = lc.health([-1.0, -1.2, -0.8, -1.1, -0.9, -1.3, -1.0, -1.05], rules, expected=0.5, sigma=1.0)
        assert got.psr_run is not None
        assert got.psr_run >= 3
        assert (got.state, got.rule) == ("breach", "cusum")

    def test_psr_floor_breach_at_exactly_the_persistence(self) -> None:
        xs = [0.3, -0.5, 0.2, -0.4, 0.1, -0.3]
        probe = lc.health(xs, dataclasses.replace(RULES, dd_envelope=1e6), expected=0.0, sigma=None)
        assert probe.psr_run is not None
        assert probe.psr_run > 0
        exact = dataclasses.replace(RULES, dd_envelope=1e6, psr_persist=probe.psr_run)
        at = lc.health(xs, exact, expected=0.0, sigma=None)
        assert (at.state, at.rule) == ("breach", "psr_floor")
        above = dataclasses.replace(RULES, dd_envelope=1e6, psr_persist=probe.psr_run + 1)
        assert lc.health(xs, above, expected=0.0, sigma=None).state == "review"

    def test_drawdown_breach_at_exactly_the_pause_fraction(self) -> None:
        rules = dataclasses.replace(RULES, dd_envelope=4.0, dd_pause_frac=1.75)
        got = lc.health([1.0, -7.0], rules, expected=0.0, sigma=None)
        assert (got.state, got.rule) == ("breach", "dd_envelope")

    def test_time_under_water_at_exactly_the_envelope_is_not_review(self) -> None:
        xs = [1.0, -0.01, -0.01, 0.5]
        got = lc.health(xs, dataclasses.replace(RULES, tuw_envelope=0.5), expected=0.0, sigma=None)
        assert (got.tuw_frac, got.state) == (0.5, "healthy")

    def test_the_floor_names_a_record_the_sprt_also_retires(self) -> None:
        got = lc.retire(12, 1, -0.5, **SPRT)
        assert got.sprt is not None
        assert got.sprt.decision == "accept_h0"
        assert got.rule == "drawdown_floor"

    def test_the_floor_retires_at_exactly_the_floor(self) -> None:
        assert lc.retire(10, 6, -0.6, **SPRT).rule == "drawdown_floor"
        assert lc.retire(10, 6, -0.59, **SPRT).outcome == "keep"

    def test_retire_refuses_bools_and_a_nan_floor(self) -> None:
        with pytest.raises(TypeError, match="bools"):
            lc.retire(True, True, None, **SPRT)
        with pytest.raises(ValueError, match="floor"):
            lc.retire(10, 5, None, **{**SPRT, "floor": math.nan})

    def test_death_rules_accept_an_index_type(self) -> None:
        class Count:
            def __index__(self) -> int:
                return 5

        rules = dataclasses.replace(RULES, psr_persist=Count())  # type: ignore[arg-type]
        assert type(rules.psr_persist) is int
        assert rules.psr_persist == 5
        record = [-1.0, -1.2, -0.8, -1.1, -0.9]
        as_int = dataclasses.replace(RULES, psr_persist=5)
        assert lc.health(record, rules, expected=0.0, sigma=None) == lc.health(record, as_int, expected=0.0, sigma=None)


class TestPickChallengers:
    @staticmethod
    def ok(name: str) -> bool:
        return name.startswith("c_") and name != "c_0"

    def test_winner_first_then_ranking_without_repeats(self) -> None:
        got = lc.pick_challengers("c_3", ["c_3", "c_0", 7, "x_1", "c_5", "c_6"], cap_free=3, eligible=self.ok)
        assert got == [("c_3", 1), ("c_5", 2), ("c_6", 3)]

    def test_an_ineligible_winner_is_skipped(self) -> None:
        assert lc.pick_challengers("c_0", ["c_2"], cap_free=2, eligible=self.ok) == [("c_2", 1)]
        assert lc.pick_challengers(None, [], cap_free=2, eligible=self.ok) == []

    def test_cap(self) -> None:
        assert lc.pick_challengers("c_1", ["c_2"], cap_free=1, eligible=self.ok) == [("c_1", 1)]
        assert lc.pick_challengers("c_1", ["c_2"], cap_free=0, eligible=self.ok) == []
