"""The shared types: the kind registry, the lane parser, the default hooks and logger."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from platform_kit.jobs.queue import Hooks, KindRegistry, null_unit, parse_lane


async def _handler(session: Any, args: dict[str, Any], job_id: int) -> dict[str, Any] | None:
    return {"ok": job_id}


def test_registry_binds_kinds_and_refuses_a_second_binding() -> None:
    reg = KindRegistry()
    assert reg.register("b")(_handler) is _handler
    reg.register("a")(_handler)
    assert reg.handler_for("a") is _handler and reg.handler_for("missing") is None
    assert reg.kinds() == ["a", "b"]
    with pytest.raises(ValueError, match="job kind"):
        reg.register("a")(_handler)


@pytest.mark.parametrize(
    ("raw", "lane"),
    [(None, None), ("", None), ("  ", None), (" , ,", None), ("a, b ,,c", ["a", "b", "c"])],
)
def test_a_blank_lane_is_any_kind_and_unknown_kinds_are_kept(raw: str | None, lane: list[str] | None) -> None:
    assert parse_lane(raw) == lane


async def test_default_hooks_record_nothing_and_log_through_stdlib(caplog: pytest.LogCaptureFixture) -> None:
    h = Hooks()
    assert h.current_unit() is None and h.trace_id() is None
    assert h.on_failure("x", None) is None and h.degraded("x") is None
    async with null_unit("k", "t:1", {}) as u, h.unit("k", "t:1", {"a": 1}) as u2:
        u.note(a=1)
        u.fail("e")
        u.cancelled()  # the null unit records nothing and raises nothing
        assert u2 is u
    caplog.set_level(logging.INFO, logger="platform_kit.jobs.queue")
    h.log.info("job_done", kind="k", id=3)
    h.log.warning("job_report_failed", job_id=3)
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        h.log.exception("job_failed", id=3)
    assert [r.getMessage() for r in caplog.records] == [
        "job_done id=3 kind='k'",
        "job_report_failed job_id=3",
        "job_failed id=3",
    ]
    assert caplog.records[2].exc_info is not None
