"""`market_ports.incremental`: window planning and the overlap basis check, both directions."""

from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal

import pytest

from market_ports import Fetcher
from market_ports.incremental import BasisCheck, Key, check_basis, pending_actions, plan_window, reach_for
from market_ports.models import CorporateAction, CorporateActionKind

NOW = dt.datetime(2026, 11, 12, 15, 0, tzinfo=dt.UTC)
DAY = dt.timedelta(days=1)
REL = 1e-5
ABS = Decimal("0.00015")


# --- plan_window (acceptance 1) -------------------------------------------------------------


def test_no_stored_bar_and_no_reach_is_a_full_fetch_from_the_earliest() -> None:
    assert plan_window(newest=None, now=NOW, overlap=5 * DAY, reach=None) == plan_window(
        newest=NOW - 3 * DAY, now=NOW, overlap=5 * DAY, reach=None, full=True
    )
    w = plan_window(newest=None, now=NOW, overlap=5 * DAY, reach=None)
    assert (w.start, w.end, w.clamped, w.full) == (None, NOW, False, True)


def test_no_stored_bar_with_a_reach_starts_at_the_floor_and_says_it_was_clamped() -> None:
    w = plan_window(newest=None, now=NOW, overlap=DAY, reach=729 * DAY)
    assert (w.start, w.clamped, w.full) == (NOW - 729 * DAY, True, True)


def test_a_stored_bar_inside_reach_starts_one_overlap_back() -> None:
    newest = NOW - 2 * DAY
    w = plan_window(newest=newest, now=NOW, overlap=DAY, reach=59 * DAY)
    assert (w.start, w.end, w.clamped, w.full) == (newest - DAY, NOW, False, False)


def test_a_start_beyond_reach_is_raised_to_the_floor() -> None:
    w = plan_window(newest=NOW - 40 * DAY, now=NOW, overlap=DAY, reach=29 * DAY)
    assert (w.start, w.clamped, w.full) == (NOW - 29 * DAY, True, False)


def test_a_start_exactly_at_the_floor_is_not_clamped() -> None:
    w = plan_window(newest=NOW - 28 * DAY, now=NOW, overlap=DAY, reach=29 * DAY)
    assert (w.start, w.clamped) == (NOW - 29 * DAY, False)


def test_a_future_newest_is_capped_at_now() -> None:
    w = plan_window(newest=NOW + 3 * DAY, now=NOW, overlap=DAY, reach=None)
    assert w.start == NOW - DAY


@pytest.mark.parametrize(
    "kwargs",
    [
        {"newest": None, "now": NOW.replace(tzinfo=None), "overlap": DAY, "reach": None},
        {"newest": NOW.replace(tzinfo=None), "now": NOW, "overlap": DAY, "reach": None},
        {"newest": None, "now": NOW, "overlap": -DAY, "reach": None},
        {"newest": None, "now": NOW, "overlap": DAY, "reach": dt.timedelta(0)},
    ],
)
def test_bad_inputs_are_refused(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"must be timezone-aware|must not be negative|must be positive"):
        plan_window(**kwargs)  # type: ignore[arg-type]


def test_reach_for_reads_every_shape_fetcher_reach_may_take() -> None:
    table = {3600: 729 * DAY}
    assert reach_for(None, 3600) is None
    assert reach_for(7 * DAY, 60) == 7 * DAY
    assert reach_for(table, 3600) == 729 * DAY
    assert reach_for(table, 86400) is None  # not listed = unlimited
    assert Fetcher.reach is None  # the default: no limit


# --- check_basis (acceptance 2) ---------------------------------------------------------------


def _series(sym: str, closes: list[str], start: dt.datetime = NOW - 10 * DAY) -> dict[Key, Decimal]:
    return {(sym, start + i * DAY): Decimal(c) for i, c in enumerate(closes)}


STORED = _series("ABC", ["100", "101", "102", "103", "104"])


def _split(ex: dt.date, sym: str = "ABC") -> CorporateAction:
    return CorporateAction(
        symbol=sym,
        vendor_symbol=sym,
        kind=CorporateActionKind.SPLIT,
        ex_date=ex,
        ratio=Decimal(4),
        source="v",
        ts_recv=NOW,
    )


def _check(fetched: dict[Key, Decimal], actions: list[CorporateAction] | None = None, **kw: object) -> BasisCheck:
    return check_basis(stored=STORED, fetched=fetched, actions=actions or [], rel_tol=REL, abs_tol=ABS, **kw)  # type: ignore[arg-type]


def test_identical_overlap_is_consistent_and_the_newest_bar_is_not_compared() -> None:
    got = _check(dict(STORED))
    assert got == BasisCheck("consistent", 4, 0, 0.0)
    assert not got.rebase


def test_a_one_in_a_million_wobble_is_consistent() -> None:
    fetched = {k: v * Decimal("1.000001") for k, v in STORED.items()}
    got = _check(fetched)
    assert got.verdict == "consistent" and got.drifted == 0
    assert got.max_rel_drift is not None and got.max_rel_drift == pytest.approx(1e-6)


def test_closes_scaled_with_no_action_is_drift() -> None:
    fetched = {k: v * Decimal("0.25") for k, v in STORED.items()}
    got = _check(fetched)
    assert (got.verdict, got.compared, got.drifted) == ("drift", 4, 4)
    assert got.rebase and got.max_rel_drift == pytest.approx(0.75)


def test_closes_scaled_with_a_split_action_is_a_corporate_action() -> None:
    fetched = {k: v * Decimal("0.25") for k, v in STORED.items()}
    got = _check(fetched, [_split((NOW - 7 * DAY).date())])
    assert got.verdict == "corporate_action" and got.drifted == 4


def test_a_late_action_behind_a_clean_overlap_is_still_a_corporate_action() -> None:
    # acceptance 7's primitive half: the ex-date left the overlap, so the overlap shows no drift,
    # but a stored bar predates the action the consumer has not applied yet.
    overlap = dict(list(STORED.items())[-2:])
    got = _check(overlap, [_split((NOW - 9 * DAY).date())])
    assert got.verdict == "corporate_action" and got.drifted == 0


def test_an_action_already_behind_every_stored_bar_or_of_another_symbol_explains_nothing() -> None:
    assert _check(dict(STORED), [_split((NOW - 30 * DAY).date())]).verdict == "consistent"
    assert _check(dict(STORED), [_split((NOW - 5 * DAY).date(), sym="XYZ")]).verdict == "consistent"


def test_an_empty_overlap_is_not_comparable_never_a_pass() -> None:
    got = _check({})
    assert got == BasisCheck("not_comparable", 0, 0, None)
    newest_only = dict(list(STORED.items())[-1:])
    assert _check(newest_only).verdict == "not_comparable"
    assert check_basis(stored={}, fetched=dict(STORED), actions=[], rel_tol=REL, abs_tol=ABS).verdict == (
        "not_comparable"
    )


def test_skip_newest_off_compares_the_newest_bar_too() -> None:
    fetched = dict(STORED)
    newest = max(STORED)
    fetched[newest] = Decimal("999")
    assert _check(fetched).verdict == "consistent"
    assert _check(fetched, skip_newest=False).verdict == "drift"


def test_the_newest_bar_is_skipped_per_symbol() -> None:
    stored = STORED | _series("XYZ", ["50", "51", "52"])
    got = check_basis(stored=stored, fetched=dict(stored), actions=[], rel_tol=REL, abs_tol=ABS)
    assert got.compared == 4 + 2


def test_a_stored_zero_does_not_divide_by_zero() -> None:
    stored = _series("ABC", ["0", "0", "1"])
    same = check_basis(stored=stored, fetched=dict(stored), actions=[], rel_tol=REL, abs_tol=ABS)
    assert same.verdict == "consistent" and same.max_rel_drift == 0.0
    moved = dict(stored)
    moved[min(stored)] = Decimal("5")
    got = check_basis(stored=stored, fetched=moved, actions=[], rel_tol=REL, abs_tol=ABS)
    assert got.verdict == "drift" and got.max_rel_drift is not None and math.isinf(got.max_rel_drift)


def test_a_one_tick_rounding_difference_is_inside_the_absolute_floor() -> None:
    stored = _series("ABC", ["1.0000", "1.0100", "1.0200"])  # rel_tol * close is under the floor here

    def verdict(delta: str) -> str:
        fetched = {k: v + Decimal(delta) for k, v in stored.items()}
        return check_basis(stored=stored, fetched=fetched, actions=[], rel_tol=REL, abs_tol=ABS).verdict

    assert verdict("0.0001") == "consistent"
    assert verdict("0.0002") == "drift"


def test_negative_tolerances_are_refused() -> None:
    with pytest.raises(ValueError, match="tolerances must not be negative"):
        check_basis(stored={}, fetched={}, actions=[], rel_tol=-1.0, abs_tol=ABS)
    with pytest.raises(ValueError, match="tolerances must not be negative"):
        check_basis(stored={}, fetched={}, actions=[], rel_tol=REL, abs_tol=Decimal("-1"))


# --- pending_actions: which actions the store has not been re-based for ----------------------


EX = dt.date(2026, 11, 9)


def test_with_a_basis_date_an_action_on_or_after_it_is_pending_and_one_before_is_retired() -> None:
    a = _split(EX)
    assert pending_actions([a], basis_asof=EX - DAY, window_start=None) == [a]
    assert pending_actions([a], basis_asof=EX, window_start=None) == [a]  # ON: may predate the vendor's post
    assert pending_actions([a], basis_asof=EX + DAY, window_start=NOW) == []  # the basis date wins over the window


def test_with_no_basis_date_only_the_window_counts_and_a_full_fetch_has_none_pending() -> None:
    inside, before = _split(EX), _split(EX - 5 * DAY, "XYZ")
    start = dt.datetime.combine(EX, dt.time(13, 30), tzinfo=dt.UTC)
    assert pending_actions([before, inside], basis_asof=None, window_start=start) == [inside]
    assert pending_actions([before, inside], basis_asof=None, window_start=None) == []
    with pytest.raises(ValueError, match="window_start"):
        pending_actions([inside], basis_asof=None, window_start=dt.datetime(2026, 11, 9, 13, 30))  # noqa: DTZ001


def test_pending_actions_feed_check_basis_end_to_end() -> None:
    late = _split(dt.date(2026, 11, 5))  # stored bars predate it: the store is on the old basis
    pend = pending_actions([late], basis_asof=dt.date(2026, 11, 4), window_start=None)
    assert _check(dict(STORED), pend).verdict == "corporate_action"
    assert pending_actions([late], basis_asof=dt.date(2026, 11, 6), window_start=None) == []
