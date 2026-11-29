"""Absence: the gated read returns the read when the input is present and ABSENT (with its reason,
never an empty list) when it is not; a reason is required; prose strips only the host's schemas."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from content_data.gate import InputGate, absent, absent_notes, absent_prose, gated, is_absent
from platform_kit.lanes.gate import SourceGate


class _Gate:
    def __init__(self, reasons: dict[str, str | None]) -> None:
        self.reasons = reasons
        self.asked: list[str] = []

    async def input_absent(self, session: Any, source_id: str) -> str | None:
        self.asked.append(source_id)
        return self.reasons.get(source_id)


def test_the_platform_gate_and_a_fake_conform() -> None:
    """SourceGate is the rule (platform-kit); InputGate must stay the shape it already has."""
    assert isinstance(_Gate({}), InputGate)
    assert inspect.iscoroutinefunction(SourceGate.input_absent)
    assert list(inspect.signature(SourceGate.input_absent).parameters)[:3] == ["self", "session", "source_id"]


async def test_gated_reads_when_present_and_never_reads_when_absent() -> None:
    calls: list[str] = []

    async def read() -> list[int]:
        calls.append("read")
        return []

    present = await gated(_Gate({}), None, "feed", read)
    assert present == [] and not is_absent(present) and calls == ["read"]
    gone = await gated(_Gate({"feed": "switched off"}), None, "feed", read)
    assert isinstance(gone, dict) and is_absent(gone) and gone["reason"] == "switched off" and calls == ["read"]


@pytest.mark.parametrize("reason", ["", "   ", None, 3])
def test_absent_needs_a_reason(reason: object) -> None:
    with pytest.raises(ValueError, match="needs a reason"):
        absent(reason)


@pytest.mark.parametrize("x", [[], {}, {"absent": "yes"}, {"absent": 1}, None, "absent"])
def test_only_the_marker_is_absent(x: object) -> None:
    assert not is_absent(x)


def test_absent_prose_strips_only_the_named_schemas() -> None:
    reason = "no rows in raw_mail.items or raw_feed.posts; ops.switches says off; other.t kept"
    assert absent_prose(reason, schemas=["ops", "raw_[a-z_]+"]) == (
        "no rows in the feed or the feed; the feed says off; other.t kept"
    )
    assert absent_prose(reason, schemas=["ops"], placeholder="X").startswith("no rows in raw_mail.items")
    assert absent_prose(reason, schemas=[]) == reason
    assert absent_prose("opsx.t and ops.t", schemas=["ops"]) == "opsx.t and the feed"


async def test_absent_notes_name_only_absent_sources_as_prose() -> None:
    gate = _Gate({"a": "ops.switches off", "b": None})
    assert await absent_notes(gate, None, ["a", "b"], schemas=("ops",)) == {"a": "the feed off"}
    assert gate.asked == ["a", "b"]
