"""hazard: the discrete-time fit, its readouts and its refusals; the scikit-survival concordance."""

from __future__ import annotations

import itertools
import math

import pytest

from learn_kit import hazard
from learn_kit.hazard import Spell

NB = 8
T_MAX = 8.0


def stream(k: int, *, events: int = 90, censored: int = 130, group: str | None = None) -> list[Spell]:
    """Every event in bucket `k`; every censor survives to the last bucket."""
    return [Spell(k + 0.5, True, group) for _ in range(events)] + [
        Spell(NB - 0.5, False, group) for _ in range(censored)
    ]


def test_the_curve_peaks_at_the_bucket_the_events_are_in() -> None:
    fit = hazard.fit(stream(6), NB, t_max=T_MAX)
    assert fit is not None
    assert fit.method == "curve"
    assert max(range(NB), key=lambda b: fit.hazards[b]) == 6
    assert all(fit.hazards[b] < 0.05 for b in range(6))
    assert hazard.hazard(fit, 6.5) == fit.hazards[6]
    assert fit.censored_frac == pytest.approx(130 / 220)


def test_survival_is_non_increasing_and_first_crossing_finds_the_roll_over() -> None:
    fit = hazard.fit(stream(4), NB, t_max=T_MAX)
    assert fit is not None
    values = [hazard.survival(fit, t + 0.5) for t in range(NB)]
    assert all(b <= a for a, b in itertools.pairwise(values))
    assert hazard.first_crossing(fit, 0.2) == 4.0
    assert hazard.first_crossing(fit, 0.999) is None
    assert hazard.first_crossing(fit, math.nan) is None


def test_thin_evidence_is_flat_at_the_pooled_rate() -> None:
    fit = hazard.fit(stream(3, events=5, censored=10), NB, t_max=T_MAX)
    assert fit is not None
    assert fit.method == "flat"
    assert set(fit.hazards) == {fit.pooled}
    assert fit.groups == {}
    assert hazard.first_crossing(fit, 0.0) == 0.0


def test_a_group_earns_its_own_curve_only_with_evidence() -> None:
    spells = stream(2, group="early") + stream(6, group="late") + stream(5, events=2, censored=3, group="thin")
    fit = hazard.fit(spells, NB, t_max=T_MAX)
    assert fit is not None
    assert set(fit.groups) == {"early", "late"}
    assert hazard.first_crossing(fit, 0.2, "early") == 2.0
    assert hazard.first_crossing(fit, 0.2, "late") == 6.0
    assert hazard.curve(fit, "thin") == fit.hazards  # a thin group reads the pooled curve
    assert hazard.curve(fit, None) == fit.hazards
    assert hazard.survival(fit, 7.5, "early") < hazard.survival(fit, 1.5, "early")


def test_the_default_edge_is_the_longest_duration_or_one() -> None:
    fit = hazard.fit([Spell(3.0, True), Spell(6.0, False)], 3)
    assert fit is not None
    assert (fit.t_max, fit.bucket_width) == (6.0, 2.0)
    zero = hazard.fit([Spell(0.0, True)], 4)
    assert zero is not None
    assert zero.t_max == 1.0


def test_ridge_zero_keeps_an_empty_bucket_at_its_anchor() -> None:
    fit = hazard.fit([Spell(0.5, True)] * 50 + [Spell(1.5, False)] * 50, 4, t_max=4.0, ridge=0.0, min_events=1)
    assert fit is not None
    assert fit.hazards[0] == 0.5
    assert fit.hazards[3] == fit.pooled  # no spell reached it: the anchor, not 0/0


def test_bucket_edges() -> None:
    assert hazard.bucket(math.inf, 1.0, 4) == 3
    assert hazard.bucket(-math.inf, 1.0, 4) == 0
    with pytest.raises(ValueError, match="NaN"):
        hazard.bucket(math.nan, 1.0, 4)
    assert hazard.bucket(-1.0, 1.0, 4) == 0
    assert hazard.bucket(99.0, 1.0, 4) == 3
    assert hazard.bucket(2.0, 0.0, 4) == 0
    assert hazard.bucket(2.0, 1.0, 1) == 0
    assert hazard.bucket(2.0, 1.0, 4) == 2


@pytest.mark.parametrize("bad", [[], [Spell(-1.0, True)], [Spell(math.inf, True)], [Spell(math.nan, False)]])
def test_nothing_measurable_fits_nothing(bad: list[Spell]) -> None:
    assert hazard.fit(bad) is None


@pytest.mark.parametrize(
    "kwargs",
    [{"ridge": -1.0}, {"ridge": math.nan}, {"t_max": 0.0}, {"t_max": math.inf}, {"n_buckets": 0}, {"n_buckets": 2.5}],
)
def test_bad_parameters_raise(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        hazard.fit([Spell(1.0, True)], **kwargs)  # type: ignore[arg-type]


def test_a_fit_is_a_frozen_value() -> None:
    fit = hazard.fit(stream(2, group="g"), NB, t_max=T_MAX)
    assert fit is not None
    with pytest.raises(TypeError):
        fit.groups["x"] = fit.groups["g"]  # type: ignore[index]
    assert hazard.survival(fit, math.inf) == hazard.survival(fit, T_MAX)


class TestConcordance:
    """The `[sksurv]` adapter."""

    @pytest.fixture(autouse=True)
    def _needs_sksurv(self) -> None:
        pytest.importorskip("sksurv")

    def test_a_discriminating_fit_beats_one_half_and_a_flat_one_is_one_half(self) -> None:
        from learn_kit.adapters.sksurv import concordance

        spells = stream(1, group="early") + stream(6, group="late")
        fit = hazard.fit(spells, NB, t_max=T_MAX)
        flat = hazard.fit(spells[:30], NB, t_max=T_MAX)
        assert fit is not None
        assert flat is not None
        held = [
            Spell(1.2, True, "early"),
            Spell(6.3, True, "late"),
            Spell(7.9, False, "late"),
            Spell(1.7, True, "early"),
        ]
        c = concordance(fit, held)
        assert c is not None
        assert c > 0.5
        assert concordance(flat, held) == 0.5
        assert concordance(fit, held, at=2.0) is not None

    def test_a_censor_at_an_events_time_is_comparable_two_events_are_not(self) -> None:
        from learn_kit.adapters.sksurv import concordance

        fit = hazard.fit(stream(1, group="early") + stream(6, group="late"), NB, t_max=T_MAX)
        assert fit is not None
        # the event at 3 (higher risk) against a censor AT 3: one comparable pair, concordant
        assert concordance(fit, [Spell(3.0, True, "early"), Spell(3.0, False, "late")]) == 1.0
        # two events at the same time: no comparable pair
        assert concordance(fit, [Spell(3.0, True, "early"), Spell(3.0, True, "late")]) is None

    def test_what_cannot_be_scored_is_none(self) -> None:
        from learn_kit.adapters.sksurv import concordance

        fit = hazard.fit(stream(2), NB, t_max=T_MAX)
        assert fit is not None
        assert concordance(fit, []) is None
        assert concordance(fit, [Spell(1.0, True)]) is None  # one spell: no pair
        assert concordance(fit, [Spell(1.0, False), Spell(2.0, False)]) is None  # every spell censored
        assert concordance(fit, [Spell(math.nan, True), Spell(2.0, False)]) is None
        assert concordance(fit, [Spell(1.0, True), Spell(2.0, False)], at=math.inf) is None
        assert concordance(fit, [Spell(2.0, True), Spell(1.0, False)]) is None  # the censor came first
        broken = hazard.HazardFit("curve", 2, 2.0, 1.0, 2, 1, 0.5, 0.5, (math.nan, 0.1))
        assert concordance(broken, [Spell(0.5, True), Spell(1.5, False)]) is None
