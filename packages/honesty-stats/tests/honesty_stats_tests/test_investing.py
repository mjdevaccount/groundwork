from __future__ import annotations

import pytest

from honesty_stats.investing import SPENT_NOTE, AlphaInvesting


def _ledger(**kw: float) -> AlphaInvesting:
    return AlphaInvesting(
        alpha=kw.get("alpha", 0.10), spend_frac=kw.get("spend_frac", 0.5), floor=kw.get("floor", 1e-4)
    )


def test_wealth_starts_at_alpha() -> None:
    s = _ledger().state()
    assert s.wealth == 0.10
    assert (s.tests, s.looks, s.rejections) == (0, 0, 0)
    assert s.can_test
    assert s.exhausted_note is None


def test_a_resumed_ledger_keeps_the_wealth_it_is_given() -> None:
    led = AlphaInvesting(alpha=0.1, spend_frac=0.5, floor=1e-4, wealth=0.02, tests=3, looks=5)
    st = led.state()
    assert (st.wealth, st.tests, st.looks) == (0.02, 3, 5)
    assert led.invest(reject=False).wealth == 0.01


def test_each_look_spends_a_fraction_and_the_next_level_shrinks() -> None:
    led = _ledger()
    a0 = led.next_alpha()
    assert a0 == pytest.approx(0.05 / 1.05)
    s = led.invest(reject=False)
    assert s.wealth == pytest.approx(0.05)
    assert led.next_alpha() < a0


def test_ungated_looks_exhaust_the_budget_and_carry_the_note() -> None:
    led = _ledger()
    for _ in range(12):
        led.invest(reject=False)
    s = led.state()
    assert not s.can_test
    assert s.exhausted_note == SPENT_NOTE


def test_a_gated_rejection_earns_the_payout_back() -> None:
    led = _ledger()
    led.invest(reject=False)
    spent = led.state().wealth
    s = led.invest(reject=True)
    assert s.wealth == pytest.approx(spent - 0.5 * spent + 0.10)
    assert s.rejections == 1


def test_looks_count_at_least_one_per_test() -> None:
    led = _ledger()
    led.invest(reject=False, n_looks=0)
    led.invest(reject=False, n_looks=7)
    s = led.state()
    assert (s.tests, s.looks) == (2, 8)


def test_the_caller_names_the_spent_note() -> None:
    led = AlphaInvesting(alpha=0.1, spend_frac=1.0, floor=0.0, spent_note="stop here")
    led.invest(reject=False)
    assert led.state().exhausted_note == "stop here"


@pytest.mark.parametrize(
    ("alpha", "spend_frac", "floor"),
    [(0.0, 0.5, 0.0), (1.0, 0.5, 0.0), (0.1, 0.0, 0.0), (0.1, 1.5, 0.0), (0.1, 0.5, -1.0)],
)
def test_bad_levels_raise(alpha: float, spend_frac: float, floor: float) -> None:
    with pytest.raises(ValueError, match="must be"):
        AlphaInvesting(alpha=alpha, spend_frac=spend_frac, floor=floor)
