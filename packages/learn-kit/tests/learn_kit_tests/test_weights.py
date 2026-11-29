"""weights: gated, shrunk, smoothed; an unknown value is never a zero edge."""

from __future__ import annotations

import math

import pytest

from learn_kit import weights as w

EARN = {"alpha": 0.3, "w_max": 2.0, "k0": 50.0}


class TestShrink:
    def test_half_shrunk_at_k0(self) -> None:
        assert w.shrink(0.2, 50, 50) == pytest.approx(0.1)
        assert w.shrink(-0.2, 150, 50) == pytest.approx(-0.15)

    def test_no_evidence_shrinks_to_zero(self) -> None:
        assert w.shrink(0.4, 0, 50) == 0.0
        assert w.shrink(0.4, -3, 50) == 0.0

    def test_zero_k0_does_not_shrink(self) -> None:
        assert w.shrink(0.4, 10, 0) == 0.4

    @pytest.mark.parametrize("value", [None, math.nan, math.inf])
    def test_unknown_value_is_none_not_zero(self, value: float | None) -> None:
        assert w.shrink(value, 100, 50) is None

    @pytest.mark.parametrize("n", [math.nan, math.inf])
    def test_unknown_sample_size_is_none(self, n: float) -> None:
        assert w.shrink(0.1, n, 50) is None

    @pytest.mark.parametrize("k0", [-1.0, math.nan])
    def test_refuses_a_bad_prior_strength(self, k0: float) -> None:
        with pytest.raises(ValueError, match="k0"):
            w.shrink(0.1, 10, k0)


class TestEarn:
    def test_trusted_moves_toward_the_shrunk_target(self) -> None:
        got = w.earn(0.3, 50, trusted=True, prior=0.0, **EARN)
        assert got.shrunk == pytest.approx(0.15)
        assert got.target == pytest.approx(0.15)
        assert got.weight == pytest.approx(0.045)
        assert (got.direction, got.trusted) == (1, True)

    def test_untrusted_decays_toward_zero_keeping_its_sign(self) -> None:
        got = w.earn(0.9, 500, trusted=False, prior=-1.0, **EARN)
        assert got.target == 0.0
        assert got.weight == pytest.approx(0.7)
        assert got.direction == -1

    def test_target_is_clamped(self) -> None:
        got = w.earn(50.0, 1e9, trusted=True, prior=0.0, alpha=1.0, w_max=2.0, k0=50.0)
        assert (got.target, got.weight, got.direction) == (2.0, 2.0, 1)
        neg = w.earn(-50.0, 1e9, trusted=True, prior=0.0, alpha=1.0, w_max=2.0, k0=50.0)
        assert (neg.target, neg.direction) == (-2.0, -1)

    def test_a_sign_reversal_decays_before_it_grows(self) -> None:
        got = w.earn(-0.5, 1e9, trusted=True, prior=0.6, alpha=0.3, w_max=2.0, k0=0.0)
        assert got.weight == pytest.approx(0.27)
        assert got.direction == 1

    def test_unknown_value_while_trusted_decays(self) -> None:
        got = w.earn(None, 100, trusted=True, prior=1.0, **EARN)
        assert (got.shrunk, got.target) == (None, 0.0)
        assert got.weight == pytest.approx(0.7)

    def test_below_the_floor_is_zero_with_no_direction(self) -> None:
        got = w.earn(0.0, 10, trusted=True, prior=1e-5, floor=1e-4, **EARN)
        assert (got.weight, got.direction) == (0.0, 0)
        assert w.earn(0.0, 10, trusted=True, prior=0.0, **EARN).direction == 0

    @pytest.mark.parametrize(
        "bad",
        [
            {"alpha": 1.5},
            {"alpha": -0.1},
            {"w_max": 0.0},
            {"floor": -1.0},
            {"prior": math.nan},
            {"alpha": math.inf},
        ],
    )
    def test_refuses_bad_parameters(self, bad: dict[str, float]) -> None:
        kwargs = {"trusted": True, "prior": 0.0, **EARN, **bad}
        with pytest.raises(ValueError, match="must be"):
            w.earn(0.1, 10, **kwargs)  # type: ignore[arg-type]


class TestTilt:
    def test_votes_agreement_with_the_earned_direction(self) -> None:
        weights = {"a": (0.5, 1), "b": (0.25, -1), "c": (1.0, 1)}
        assert w.tilt(weights, {"a": 2.0, "b": 3.0, "c": -0.1}) == pytest.approx(0.5 - 0.25 - 1.0)

    def test_no_reading_does_not_vote(self) -> None:
        weights = {"a": (0.5, 1), "b": (0.5, 1), "c": (0.5, 1), "d": (0.5, 1)}
        assert w.tilt(weights, {"b": None, "c": math.nan, "d": 0.0}) == 0.0

    @pytest.mark.parametrize("bad", [(math.nan, -1), (math.inf, 1), (1.0, math.nan)])
    def test_an_unknown_weight_is_no_vote_never_the_cap(self, bad: tuple[float, int]) -> None:
        assert w.tilt({"a": bad, "b": (0.25, 1)}, {"a": 0.5, "b": 0.5}) == 0.25

    def test_clamped_to_the_cap(self) -> None:
        weights = dict.fromkeys("abcdef", (2.0, 1))
        assert w.tilt(weights, dict.fromkeys("abcdef", 1.0)) == 1.0
        assert w.tilt(weights, dict.fromkeys("abcdef", -1.0), cap=3.0) == -3.0

    @pytest.mark.parametrize("cap", [0.0, -1.0, math.inf])
    def test_refuses_a_bad_cap(self, cap: float) -> None:
        with pytest.raises(ValueError, match="cap"):
            w.tilt({}, {}, cap=cap)

    def test_opposite_overflowing_votes_cancel_to_no_vote(self) -> None:
        weights = {"a": (1e308, 10**10), "b": (1e308, -(10**10))}
        assert w.tilt(weights, {"a": 1.0, "b": 1.0}) == 0.0
        assert w.tilt({"a": (1e308, 10**10)}, {"a": 1.0}) == 1.0
