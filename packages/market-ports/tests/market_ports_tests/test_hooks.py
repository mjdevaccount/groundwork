from __future__ import annotations

import datetime as dt
import logging

import pytest

from market_ports import Hooks
from market_ports.hooks import (
    AttemptFailedEvent,
    ContractViolationEvent,
    LimiterWaitEvent,
    QuotaEvent,
    ResultEvent,
)


def test_unset_hooks_are_no_ops() -> None:
    h = Hooks()
    h.result(ResultEvent("quotes", "p", 0, 1, None, ()))
    h.contract_violation(ContractViolationEvent("p", "quotes", "x"))
    h.limiter_wait(LimiterWaitEvent("p", 0.0))
    h.attempt_failed(AttemptFailedEvent("p", 1, 503, "HTTPStatusError"))
    h.quota(QuotaEvent("p", 120, 1, 119, None, "/x"))


def test_every_hook_is_delivered() -> None:
    got: list[object] = []
    h = Hooks(
        on_result=got.append,
        on_contract_violation=got.append,
        on_limiter_wait=got.append,
        on_attempt_failed=got.append,
        on_quota=got.append,
    )
    events = [
        ResultEvent("quotes", "p", 1, 3, dt.timedelta(seconds=2), ()),
        ContractViolationEvent("p", "quotes", "x"),
        LimiterWaitEvent("p", 0.25),
        AttemptFailedEvent("p", 2, None, "ConnectError"),
        QuotaEvent("p", 120, 100, 20, dt.datetime(2030, 1, 1, tzinfo=dt.UTC), "/x"),
    ]
    h.result(events[0])  # type: ignore[arg-type]
    h.contract_violation(events[1])  # type: ignore[arg-type]
    h.limiter_wait(events[2])  # type: ignore[arg-type]
    h.attempt_failed(events[3])  # type: ignore[arg-type]
    h.quota(events[4])  # type: ignore[arg-type]
    assert got == events


def test_a_raising_hook_is_logged_and_swallowed(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # another test's tool may configure logging with disable_existing_loggers; undo it here
    monkeypatch.setattr(logging.getLogger("market_ports.hooks"), "disabled", False)

    def bad(event: object) -> None:
        raise RuntimeError("metrics backend down")

    with caplog.at_level(logging.WARNING, logger="market_ports.hooks"):
        Hooks(on_limiter_wait=bad).limiter_wait(LimiterWaitEvent("p", 0.1))
    assert "hook" in caplog.text and "metrics backend down" in caplog.text
