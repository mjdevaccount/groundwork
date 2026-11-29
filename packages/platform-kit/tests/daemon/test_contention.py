"""retry_contention and the sqlkit classifiers it reads. Pure: no database, no sleeping, the
full-jitter draw pinned, so these assert the DECISION (what is retryable, how long it waits, when
it gives up) rather than a timing outcome."""

from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING

import pytest
from tenacity import RetryCallState

from platform_kit.daemon.contention import (
    BASE_DELAY_S,
    MAX_DELAY_S,
    RetryEvent,
    contention_wait,
    retry_contention,
)
from platform_kit.sqlkit import CONTENTION_SQLSTATES, is_contention, is_wire_desync, sqlstate

if TYPE_CHECKING:
    from collections.abc import Callable

#: libpq's own text for a protocol desync, verbatim
DESYNC_TEXT = (
    'message contents do not agree with length in message type "C"\n'
    'lost synchronization with server: got message type " ", length 807416064'
)


class _PgError(Exception):
    """Stand-in for a driver error: the classifier reads `.sqlstate` by duck typing."""

    def __init__(self, sqlstate: str | None, text: str = "") -> None:
        super().__init__(text or f"pg error {sqlstate}")
        self.sqlstate = sqlstate


def _wire(text: str = DESYNC_TEXT) -> _PgError:
    return _PgError(None, text)


def _delay(attempt: int, rand: float) -> float:
    """The wait after 1-based `attempt`, the uniform draw pinned to `rand` of its window."""
    with pytest.MonkeyPatch.context() as mp:  # tenacity.wait draws from `random`
        mp.setattr(random, "uniform", lambda a, b: a + rand * (b - a))
        rs = RetryCallState(None, None, (), {})  # type: ignore[arg-type]
        rs.attempt_number = attempt
        return contention_wait()(rs)


@pytest.fixture
def pinned_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the full-jitter draw to the top of its window: each sleep is its deterministic ceiling."""
    monkeypatch.setattr(random, "uniform", lambda _lo, hi: hi)


# -- classification ---------------------------------------------------------------------------------
@pytest.mark.parametrize("sqlstate", sorted(CONTENTION_SQLSTATES))
def test_contention_sqlstates_are_retryable(sqlstate: str) -> None:
    assert is_contention(_PgError(sqlstate)) is True
    assert {"55P03", "40001", "40P01"} == CONTENTION_SQLSTATES


@pytest.mark.parametrize(
    "sqlstate",
    [
        "23505",  # unique_violation: deterministic, a retry buys nothing but noise
        "23503",  # foreign_key_violation
        "22P02",  # invalid_text_representation: a DATA bug, it surfaces on attempt 1
        "42P01",  # undefined_table: a schema bug, not contention
        "25P02",  # in_failed_sql_transaction: retrying inside a poisoned transaction hides the real error
        "57014",  # query_canceled (statement_timeout): not the lock class
    ],
)
def test_data_and_schema_errors_are_never_retryable(sqlstate: str) -> None:
    assert is_contention(_PgError(sqlstate)) is False


def test_an_error_without_a_sqlstate_is_not_contention() -> None:
    assert is_contention(ValueError("boom")) is False
    assert is_contention(_PgError(None)) is False


def test_a_desync_is_recognised_by_text_and_only_without_a_sqlstate() -> None:
    assert is_wire_desync(_wire()) is True
    assert is_wire_desync(_wire("lost synchronization with server: got message type")) is True
    assert is_wire_desync(_PgError("23505", DESYNC_TEXT)) is False  # a server error always has a SQLSTATE


@pytest.mark.parametrize(
    "text",
    [
        "server closed the connection unexpectedly",
        "connection refused",
        "password authentication failed for user",
        "connection timeout expired",
        "consuming input failed: SSL SYSCALL error: EOF detected",
        "",
    ],
)
def test_other_connection_failures_are_not_the_desync_class(text: str) -> None:
    """MUST-NOT-FIRE: the retry set may not creep toward 'connection errors we saw once'."""
    assert is_wire_desync(_wire(text)) is False
    assert is_contention(_wire(text)) is False


def test_a_wrapped_driver_error_is_read_through_its_wrapper() -> None:
    """SQLAlchemy raises its own OperationalError around the driver's: the SQLSTATE sits on `.orig`.
    Read only off the wrapper, contention would never retry and a server error would pass as a desync."""
    sa_exc = pytest.importorskip("sqlalchemy.exc")
    lock = sa_exc.OperationalError("INSERT ...", {}, _PgError("55P03"))
    assert sqlstate(lock) == "55P03" and is_contention(lock) is True
    server = sa_exc.OperationalError("INSERT ...", {}, _PgError("23505", DESYNC_TEXT))
    assert is_wire_desync(server) is False
    wire = sa_exc.OperationalError("INSERT ...", {}, _wire())
    assert sqlstate(wire) is None and is_wire_desync(wire) is True


def test_a_chained_cause_is_read_when_there_is_no_orig() -> None:
    outer = RuntimeError("wrapped")
    outer.__cause__ = _PgError("40001")
    assert sqlstate(outer) == "40001" and is_contention(outer) is True
    assert sqlstate(RuntimeError("plain")) is None


def test_a_wrapped_contention_error_is_retried_and_reported_with_its_sqlstate() -> None:
    sa_exc = pytest.importorskip("sqlalchemy.exc")
    events: list[RetryEvent] = []
    calls = {"n": 0}

    def fn() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise sa_exc.OperationalError("INSERT ...", {}, _PgError("55P03"))
        return "written"

    assert retry_contention(fn, sleep=lambda _s: None, on_retry=events.append) == "written"
    assert [e.sqlstate for e in events] == ["55P03"]


# -- the wait ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("attempt", [1, 2, 3, 4, 5, 50])
@pytest.mark.parametrize("r", [0.0, 0.25, 1.0])
def test_the_wait_is_full_jitter_under_a_doubling_cap(attempt: int, r: float) -> None:
    """rand * min(cap, base * 2**(n-1)): the floor reaches 0 (full jitter), the cap holds."""
    assert _delay(attempt, r) == pytest.approx(r * min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1)))


# -- the loop ---------------------------------------------------------------------------------------
def _recorder() -> tuple[list[float], Callable[[float], None]]:
    slept: list[float] = []
    return slept, slept.append


def test_a_first_attempt_success_does_not_sleep_or_call_a_hook() -> None:
    slept, sleep = _recorder()
    events: list[RetryEvent] = []
    assert retry_contention(lambda: "ok", sleep=sleep, on_retry=events.append, on_giveup=events.append) == "ok"
    assert slept == [] and events == []


def test_contention_is_retried_then_lands(pinned_jitter: None) -> None:
    slept, sleep = _recorder()
    calls = {"n": 0}
    events: list[RetryEvent] = []

    def fn() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _PgError("55P03")
        return "written"

    assert retry_contention(fn, sleep=sleep, on_retry=events.append) == "written"
    assert calls["n"] == 2
    assert slept == [pytest.approx(BASE_DELAY_S)]
    (ev,) = events
    assert (ev.attempt, ev.max_attempts, ev.sqlstate, ev.wire_desync) == (1, 3, "55P03", False)
    assert ev.delay_s == pytest.approx(BASE_DELAY_S)


def test_it_gives_up_after_max_attempts_and_reraises_the_original(pinned_jitter: None) -> None:
    """Give-up RAISES: a swallowed failure is a silent hole."""
    slept, sleep = _recorder()
    retries: list[RetryEvent] = []
    giveups: list[RetryEvent] = []
    err = _PgError("40P01")

    def fn() -> None:
        raise err

    with pytest.raises(_PgError) as ei:
        retry_contention(fn, sleep=sleep, on_retry=retries.append, on_giveup=giveups.append)
    assert ei.value is err
    assert [e.attempt for e in retries] == [1, 2]
    assert len(slept) == 2  # between attempts, not after the last
    (g,) = giveups
    assert (g.attempt, g.delay_s, g.error) == (3, None, err)


def test_a_non_retryable_error_fails_at_once_with_no_hook() -> None:
    slept, sleep = _recorder()
    events: list[RetryEvent] = []
    calls = {"n": 0}

    def fn() -> None:
        calls["n"] += 1
        raise _PgError("23505")

    with pytest.raises(_PgError):
        retry_contention(fn, sleep=sleep, on_retry=events.append, on_giveup=events.append)
    assert calls["n"] == 1 and slept == [] and events == []


def test_max_attempts_is_honoured() -> None:
    calls = {"n": 0}

    def fn() -> None:
        calls["n"] += 1
        raise _PgError("40001")

    with pytest.raises(_PgError):
        retry_contention(fn, max_attempts=5, sleep=lambda _s: None)
    assert calls["n"] == 5


def test_a_desync_is_retried_and_flagged_unless_refused() -> None:
    events: list[RetryEvent] = []
    calls = {"n": 0}

    def fn() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _wire()
        return "written"

    assert retry_contention(fn, sleep=lambda _s: None, on_retry=events.append) == "written"
    (ev,) = events
    assert ev.wire_desync is True and ev.sqlstate is None

    calls["n"] = 0
    with pytest.raises(_PgError):
        retry_contention(fn, sleep=lambda _s: None, wire_desync=False)
    assert calls["n"] == 1


def test_a_non_string_sqlstate_reads_as_none() -> None:
    class _Odd(Exception):
        sqlstate = 55

    events: list[RetryEvent] = []
    with pytest.raises(_Odd):
        retry_contention(_raise(_Odd()), sleep=lambda _s: None, on_giveup=events.append)
    assert events == []  # not contention: raised at once


def _raise(exc: BaseException) -> Callable[[], None]:
    def fn() -> None:
        raise exc

    return fn


def test_a_raising_hook_is_logged_and_never_changes_the_outcome(caplog: pytest.LogCaptureFixture) -> None:
    def bad(_e: RetryEvent) -> None:
        raise RuntimeError("ledger down")

    calls = {"n": 0}

    def fn() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _PgError("55P03")
        return "written"

    with caplog.at_level(logging.WARNING, logger="platform_kit.daemon.contention"):
        assert retry_contention(fn, sleep=lambda _s: None, on_retry=bad) == "written"
        with pytest.raises(_PgError):
            retry_contention(_raise(_PgError("55P03")), max_attempts=1, sleep=lambda _s: None, on_giveup=bad)
    assert [r.getMessage().split()[0] for r in caplog.records] == ["contention_hook_failed"] * 2


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"max_attempts": 0}, "max_attempts"),
        ({"base_delay_s": -0.1}, "base_delay_s"),
        ({"base_delay_s": 2.0, "max_delay_s": 1.0}, "max_delay_s"),
    ],
)
def test_bad_bounds_are_refused_before_the_first_attempt(kw: dict[str, float], match: str) -> None:
    calls: list[int] = []
    with pytest.raises(ValueError, match=match):
        retry_contention(lambda: calls.append(1), **kw)  # type: ignore[arg-type]
    assert calls == []
