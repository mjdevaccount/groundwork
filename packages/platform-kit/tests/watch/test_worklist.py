"""watch.worklist.judge: a window of work-list verdicts -> one Probe (jammed > filling > silent > ok)."""

from __future__ import annotations

import pytest

from platform_kit.watch.spec import Status
from platform_kit.watch.worklist import judge

ROWS = [
    {"worklist": "grade_b", "status": "jammed"},
    {"worklist": "grade_a", "status": "jammed"},
    {"name": "grade_c", "status": "filling"},
]


def test_must_fire_a_jammed_pass_is_down_and_names_every_jammed_list_once() -> None:
    p = judge({"jammed": 2, "filling": 1, "healthy": 9}, [*ROWS, ROWS[0]])
    assert p.status is Status.DOWN
    assert "grade_a, grade_b --" in p.detail and "grade_c" not in p.detail
    assert p.metrics == {"jammed": 2, "filling": 1, "healthy": 9}


def test_filling_without_a_jam_is_warn_and_reads_the_name_key_too() -> None:
    p = judge({"filling": 1, "healthy": 3}, ROWS, window="6h")
    assert p.status is Status.WARN and p.detail == "1 filling work-list pass(es) in 6h: grade_c"


@pytest.mark.parametrize("counts", [{}, {"healthy": 0}, {"jammed": 0, "filling": None}])
def test_must_fire_silence_is_insufficient_never_ok(counts: dict[str, int | None]) -> None:
    p = judge(counts)
    assert p.status is Status.INSUFFICIENT and "silent, not clean" in p.detail


def test_healthy_passes_alone_are_ok() -> None:
    p = judge({"healthy": 4})
    assert p.status is Status.OK and p.detail.startswith("4 healthy")
    assert judge({"other": 1}).status is Status.OK  # a verdict of some kind ran: not silence
