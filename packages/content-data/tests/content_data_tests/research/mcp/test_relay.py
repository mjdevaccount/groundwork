"""usecases.relay: the gate, the error mapping, and the one log line (never the query text)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from structlog.testing import capture_logs

from content_data.research.mcp.domain.identity import query_hash
from content_data.research.mcp.usecases import relay as relay_mod
from content_data.research.mcp.usecases.relay import Relay, RelayError


class _Up:
    def __init__(self, answer: tuple[int, dict[str, Any]] | BaseException = (200, {"ok": 1})):
        self.answer = answer
        self.bodies: list[dict[str, Any]] = []
        self.hold: asyncio.Event | None = None

    async def post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
        self.bodies.append(body)
        if self.hold is not None:
            await self.hold.wait()
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    async def get_status(self, path: str, timeout_s: float) -> int:
        return 200


async def test_unset_optionals_dropped_and_the_caller_stamped_over_any_given() -> None:
    up = _Up()
    out = await Relay(up).call("mcp:ws", "search", "/search", {"query": "q", "x": None, "caller": "z"}, 1)
    assert out == {"ok": 1}
    assert up.bodies == [{"query": "q", "caller": "mcp:ws"}]


async def test_no_caller_is_refused_before_upstream() -> None:
    up = _Up()
    with pytest.raises(RelayError, match="unauthenticated"):
        await Relay(up).call("", "search", "/search", {"query": "q"}, 1)
    assert up.bodies == []


@pytest.mark.parametrize(
    ("answer", "match", "status"),
    [
        ((502, {"error": "searxng failed"}), "returned 502: searxng failed", 502),
        (ConnectionError("x"), "unreachable: ConnectionError", "unreachable"),
        (TimeoutError(), "timed out", "timeout"),
    ],
)
async def test_failures_are_relay_errors_and_each_gets_its_line(
    answer: tuple[int, dict[str, Any]] | BaseException, match: str, status: int | str
) -> None:
    with capture_logs() as logs, pytest.raises(RelayError, match=match):
        await Relay(_Up(answer)).call("mcp:ws", "search", "/search", {"query": "secret text"}, 1)
    [line] = [x for x in logs if x["event"] == "tool_call"]
    assert (line["status"], line["caller"], line["tool"]) == (status, "mcp:ws", "search")
    assert line["query_hash"] == query_hash("secret text")
    assert "secret text" not in repr(logs)


async def test_an_overall_timeout_bounds_a_hung_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    up = _Up()
    up.hold = asyncio.Event()
    monkeypatch.setattr(relay_mod, "OVERALL_SLACK_S", 0.0)
    with pytest.raises(RelayError, match="timed out"):
        await Relay(up).call("mcp:ws", "search", "/search", {"query": "q"}, 0.05)


async def test_a_full_gate_refuses_as_busy_and_releases_on_return() -> None:
    up = _Up()
    up.hold = asyncio.Event()
    relay = Relay(up, max_in_flight=1, busy_wait_s=0.05)
    first = asyncio.create_task(relay.call("mcp:a", "search", "/search", {"query": "q"}, 5))
    await asyncio.sleep(0)
    with capture_logs() as logs, pytest.raises(RelayError, match="busy: 1 calls in flight"):
        await relay.call("mcp:b", "search", "/search", {"query": "q"}, 5)
    assert [x["status"] for x in logs if x["event"] == "tool_call"] == ["busy"]
    up.hold.set()
    assert await first == {"ok": 1}
    assert await relay.call("mcp:b", "search", "/search", {"query": "q"}, 5) == {"ok": 1}
