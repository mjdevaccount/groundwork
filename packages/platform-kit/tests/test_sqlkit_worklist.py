"""platform_kit.sqlkit worklist verdict: the two tiers, both directions, and the note hook that keeps healthy."""

from __future__ import annotations

import logging
from typing import Any

from platform_kit import sqlkit
from platform_kit.sqlkit import WORKLIST_FILLING, WORKLIST_HEALTHY, WORKLIST_JAMMED, worklist_assess


def test_a_full_scan_that_graded_nothing_is_jammed_with_or_without_a_blocked_reason() -> None:
    assert worklist_assess(scanned=500, graded=0, blocked=500, limit=500).status == WORKLIST_JAMMED
    h = worklist_assess(scanned=500, graded=0, blocked=0, limit=500)
    assert h.status == WORKLIST_JAMMED
    assert not h.ok


def test_a_partial_scan_that_graded_nothing_is_merely_quiet() -> None:
    assert worklist_assess(scanned=12, graded=0, blocked=12, limit=500).ok


def test_residue_at_half_the_cap_is_filling_and_just_under_is_healthy() -> None:
    assert worklist_assess(scanned=400, graded=100, blocked=250, limit=500).status == WORKLIST_FILLING
    assert worklist_assess(scanned=400, graded=100, blocked=249, limit=500).ok


def test_progress_does_not_clear_filling() -> None:
    # the head can silt up while the tail still moves: that is how a jam arrives gradually
    assert worklist_assess(scanned=500, graded=1, blocked=300, limit=500).status == WORKLIST_FILLING


def test_a_zero_limit_never_claims_a_jam() -> None:
    assert worklist_assess(scanned=9999, graded=0, blocked=9999, limit=0).ok


def test_the_payload_shape_and_the_durable_word() -> None:
    jam = worklist_assess(scanned=500, graded=0, blocked=500, limit=500)
    assert jam.as_dict() == {
        "worklist_status": "jammed",
        "pending_scanned": 500,
        "blocked": 500,
        "worklist_jammed": True,
    }
    assert jam.word == WORKLIST_JAMMED
    ok = worklist_assess(scanned=1, graded=1, blocked=0, limit=500)
    assert ok.as_dict()["worklist_status"] is None
    assert ok.word == WORKLIST_HEALTHY


class _Events:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def error(self, event: str, /, **kw: Any) -> None:
        self.calls.append(("error", event, kw))

    def warning(self, event: str, /, **kw: Any) -> None:
        self.calls.append(("warning", event, kw))


def test_check_logs_at_the_tier_and_notes_every_verdict_healthy_included() -> None:
    ev, notes = _Events(), []
    note = lambda name, h: notes.append((name, h.word))  # noqa: E731
    sqlkit.worklist_check("grade", scanned=500, graded=0, blocked=9, limit=500, log=ev, note=note, run=7)
    sqlkit.worklist_check("grade", scanned=400, graded=1, blocked=300, limit=500, log=ev, note=note)
    sqlkit.worklist_check("grade", scanned=3, graded=3, blocked=0, limit=500, log=ev, note=note)
    assert [(lvl, e) for lvl, e, _ in ev.calls] == [
        ("error", "grade_worklist_jammed"),
        ("warning", "grade_worklist_filling"),
    ]
    assert ev.calls[0][2] == {"scanned": 500, "limit": 500, "blocked": 9, "run": 7}
    assert notes == [("grade", "jammed"), ("grade", "filling"), ("grade", "healthy")]


def test_without_a_logger_the_verdict_lands_on_the_stdlib_logger(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="platform_kit.sqlkit"):
        h = sqlkit.worklist_check("g", scanned=10, graded=0, blocked=10, limit=10)
    assert h.status == WORKLIST_JAMMED
    assert "g_worklist_jammed blocked=10 limit=10 scanned=10" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="platform_kit.sqlkit"):
        sqlkit.worklist_check("g", scanned=10, graded=5, blocked=5, limit=10)
    assert "g_worklist_filling" in caplog.text
