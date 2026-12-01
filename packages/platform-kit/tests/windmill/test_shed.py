"""platform_kit.windmill.shed and .cron: Windmill's delay arithmetic, the retry_if gate in both
directions, and the cron-gap reading that decides no_flow_overlap."""

from __future__ import annotations

import json
import re

import pytest

from platform_kit.windmill import cron, shed


def test_the_policy_waits_60_120_240_480_960s_past_the_shed_deadman() -> None:
    assert shed.delays_s(shed.SHED_RETRY) == [60, 120, 240, 480, 960]
    assert shed.SHED_WINDOW_S == 1860 > shed.SHED_MAX_S


def test_delays_follow_windmill_constant_first_then_exponent_counting_every_attempt() -> None:
    r = {"constant": {"attempts": 2, "seconds": 30}, "exponential": {"attempts": 2, "multiplier": 1, "seconds": 3}}
    assert shed.delays_s(r) == [30, 30, 27, 81]


def test_an_exponent_misread_as_a_step_is_the_hour_plus_shape() -> None:
    old = {"exponential": {"attempts": 3, "multiplier": 6, "random_factor": 20, "seconds": 50}}
    d = shed.delays_s(old)
    assert d[0] == pytest.approx(240)  # 6 * 50 at the low end of 20% jitter
    assert d[1] > shed.MAX_SANE_DELAY_S
    assert d[2] == shed.WINDMILL_MAX_DELAY_S


@pytest.mark.parametrize("r", [None, {}])
def test_no_retry_is_no_wait(r) -> None:
    assert shed.delays_s(r) == []
    assert shed.window_s(r) == 0


def _retries(result: object) -> bool:
    """Evaluate retry_if the way Windmill does, on JSON.stringify(result) (compact separators)."""
    m = re.fullmatch(r"/(.+)/\.test\(JSON\.stringify\(result\)\)", shed.SHED_RETRY_IF)
    assert m, "retry_if changed shape -- update this evaluator with it"
    return re.search(m.group(1), json.dumps(result, separators=(",", ":"))) is not None


@pytest.mark.parametrize(
    ("result", "want"),
    [
        ({"error": {"message": 'HTTP 503: {"status": "degraded_planned"}'}}, True),
        ({"error": {"name": "ConnectError", "message": "All connection attempts failed"}}, True),
        # a dependency's ConnectError quoted inside a 503 body: the route may have done work
        (
            {
                "error": {
                    "name": "RuntimeError",
                    "message": 'HTTP 503: {"status": "upstream_unavailable", "error": "ConnectError: refused"}',
                }
            },
            False,
        ),
        ({"error": {"message": 'HTTP 409: {"status": "hours_fenced"}'}}, False),
        ({"error": {"message": "HTTP 500: Internal Server Error"}}, False),
        ({"error": {"name": "ReadTimeout", "message": "timed out"}}, False),
    ],
)
def test_retry_if_retries_the_shed_and_the_unsent_request_only(result, want) -> None:
    assert _retries(result) is want


def test_the_gate_and_the_shed_body_share_one_word() -> None:
    assert shed.SHED_STATUS in shed.SHED_RETRY_IF
    assert shed.SHED_RETRY["retry_if"]["expr"] == shed.SHED_RETRY_IF
    assert "random_factor" not in shed.SHED_RETRY["exponential"]


@pytest.mark.parametrize(
    ("expr", "gap"),
    [
        ("0 0-59/2 9-16 * * 1-5", 120),
        ("0 0,30 9-16 * * 1-5", 1800),
        ("0 */5 * * * *", 300),
        ("0 0 6 * * 1-5", 86400),  # Mon-Fri daily: the shortest gap is a weekday to the next
        ("0 0 6 * * 7", None),  # Sunday (7, which Windmill takes): once in a week
        ("*/15 * * * * *", 15),  # a non-literal seconds field is read, not dropped
    ],
)
def test_min_gap_reads_six_field_windmill_crons(expr, gap) -> None:
    assert cron.min_gap_s(expr) == gap


@pytest.mark.parametrize(
    ("expr", "want"),
    [
        ("0 0-59/2 9-16 * * 1-5", True),
        ("0 0,30 9-16 * * 1-5", True),
        ("0 0 9-16 * * 1-5", False),
        ("0 0 6 * * 7", False),
    ],
)
def test_needs_no_overlap_when_the_cadence_is_inside_the_window(expr, want) -> None:
    assert cron.needs_no_overlap(expr) is want


def test_a_caller_window_overrides_the_shed_window() -> None:
    assert cron.needs_no_overlap("0 0 9-16 * * 1-5", window_s=7200) is True
