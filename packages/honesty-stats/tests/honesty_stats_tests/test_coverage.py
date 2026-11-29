"""coverage: the window classifier, one case per failure shape it exists to tell apart."""

from __future__ import annotations

import datetime as dt

import pytest

from honesty_stats import coverage as cv

TZ = dt.timezone(dt.timedelta(hours=-4))
OPEN = dt.datetime(2026, 1, 5, 9, 30, tzinfo=TZ)
CLOSE = dt.datetime(2026, 1, 5, 16, 0, tzinfo=TZ)


def _at(hh: int, mm: int) -> dt.datetime:
    return dt.datetime(2026, 1, 5, hh, mm, tzinfo=TZ)


def _grade(actual: int, first: dt.datetime, last: dt.datetime, **kw: float) -> cv.WindowCoverage:
    return cv.classify(
        expected=195, actual=actual, first_ts=first, last_ts=last, window_open=OPEN, window_close=CLOSE, **kw
    )


def test_a_whole_window_is_complete() -> None:
    got = _grade(195, _at(9, 30), _at(15, 58))
    assert got.verdict == cv.COMPLETE
    assert got.usable is True
    assert got.reasons == ()
    assert got.coverage_pct == 1.0


def test_a_capture_that_died_partway_is_truncated_at_the_close_not_quiet() -> None:
    got = _grade(49, _at(9, 30), _at(11, 6))
    assert got.verdict == cv.TRUNCATED
    assert got.usable is False
    assert got.head_missing_min == 0.0
    assert got.tail_missing_min == pytest.approx(294.0)
    assert any("at the close" in r for r in got.reasons)
    assert "coverage 49/195" in got.reasons


def test_a_late_start_is_truncated_at_the_open() -> None:
    got = _grade(128, _at(11, 45), _at(15, 58))
    assert got.verdict == cv.TRUNCATED
    assert got.head_missing_min == pytest.approx(135.0)
    assert any("at the open" in r for r in got.reasons)


def test_a_double_cadence_is_an_overrun() -> None:
    got = _grade(331, _at(9, 30), _at(15, 58))
    assert got.verdict == cv.OVERRUN
    assert got.usable is False
    assert got.reasons == ("331 samples vs 195 expected (170% cadence)",)


def test_interior_holes_are_sparse() -> None:
    assert _grade(150, _at(9, 30), _at(15, 58)).verdict == cv.SPARSE


def test_one_long_interior_gap_is_sparse_above_the_count_floor() -> None:
    got = _grade(176, _at(9, 30), _at(15, 58), max_gap_min=41.9)
    assert got.verdict == cv.SPARSE
    assert "42m interior gap" in got.reasons
    assert _grade(195, _at(9, 30), _at(15, 58), max_gap_min=2.4).verdict == cv.COMPLETE


def test_a_truncated_window_stays_truncated_with_a_hole() -> None:
    assert _grade(49, _at(9, 30), _at(11, 6), max_gap_min=60.0).verdict == cv.TRUNCATED


def test_a_shortened_window_graded_against_its_own_count_is_complete() -> None:
    close = _at(13, 0)
    whole = cv.classify(
        expected=97, actual=97, first_ts=_at(9, 30), last_ts=_at(12, 58), window_open=OPEN, window_close=close
    )
    assert whole.verdict == cv.COMPLETE
    assert _grade(97, _at(9, 30), _at(12, 58)).verdict == cv.TRUNCATED


def test_thresholds_are_parameters() -> None:
    assert _grade(176, _at(9, 30), _at(15, 58), complete_min_coverage=0.95).verdict == cv.SPARSE
    assert _grade(195, _at(10, 0), _at(15, 58), truncation_min=45.0).verdict == cv.COMPLETE
    assert _grade(230, _at(9, 30), _at(15, 58), overrun_max_coverage=1.1).verdict == cv.OVERRUN
    assert _grade(195, _at(9, 30), _at(15, 58), max_gap_min=20.0, interior_gap_min=30.0).verdict == cv.COMPLETE


def test_an_unknown_open_or_close_is_not_judged() -> None:
    got = cv.classify(
        expected=195, actual=195, first_ts=_at(11, 0), last_ts=_at(12, 0), window_open=None, window_close=None
    )
    assert got.verdict == cv.COMPLETE
    assert got.head_missing_min is None
    assert got.tail_missing_min is None


def test_zero_samples_is_unknown_never_complete() -> None:
    got = cv.classify(expected=195, actual=0, first_ts=None, last_ts=None, window_open=OPEN, window_close=CLOSE)
    assert got.verdict == cv.UNKNOWN
    assert got.coverage_pct == 0.0
    assert got.reasons == ("zero samples captured",)


def test_samples_without_timestamps_are_unknown() -> None:
    got = cv.classify(expected=195, actual=5, first_ts=None, last_ts=None, window_open=OPEN, window_close=CLOSE)
    assert got.verdict == cv.UNKNOWN
    assert got.coverage_pct is None


def test_no_expectation_or_no_count_is_unknown() -> None:
    no_expected = cv.classify(
        expected=None, actual=195, first_ts=None, last_ts=None, window_open=None, window_close=None
    )
    assert no_expected.verdict == cv.UNKNOWN
    assert no_expected.reasons == ("no expected sample count",)
    unread = cv.classify(expected=195, actual=None, first_ts=None, last_ts=None, window_open=OPEN, window_close=CLOSE)
    assert unread.verdict == cv.UNKNOWN
    assert unread.reasons == ("sample count not read",)
    assert unread.coverage_pct is None


def test_naive_and_aware_timestamps_raise() -> None:
    with pytest.raises(TypeError):
        cv.classify(
            expected=195,
            actual=195,
            first_ts=dt.datetime(2026, 1, 5, 9, 30),  # noqa: DTZ001 - the naive half of the mix
            last_ts=_at(15, 58),
            window_open=OPEN,
            window_close=CLOSE,
        )


def test_is_usable_is_fail_closed() -> None:
    assert cv.is_usable(cv.COMPLETE) is True
    for v in (cv.SPARSE, cv.TRUNCATED, cv.OVERRUN, cv.UNKNOWN, None, "", "ok"):
        assert cv.is_usable(v) is False, v
    assert set(cv.VERDICTS) == {"complete", "sparse", "truncated", "overrun", "unknown"}
