"""usecases.readiness: 200 only when the bearer hop AND the proxy's keys both work."""

from __future__ import annotations

from typing import Any

import pytest

from content_data.research.mcp.usecases.readiness import readiness


class _Up:
    def __init__(self, answer: int | BaseException) -> None:
        self.answer = answer

    async def post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
        raise AssertionError("readiness never POSTs")

    async def get_status(self, path: str, timeout_s: float) -> int:
        assert path == "/inflight"
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class _Keys:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    async def probe(self) -> tuple[bool, str]:
        return self.ok, "" if self.ok else "ConnectError: https://t.test/certs"


@pytest.mark.parametrize(
    ("answer", "expect"),
    [
        (200, (200, {"status": "ready"})),
        (401, (503, {"status": "not ready", "upstream": 401})),
        (ConnectionError("x"), (503, {"status": "not ready", "upstream": "ConnectionError"})),
        (TimeoutError(), (503, {"status": "not ready", "upstream": "TimeoutError"})),
    ],
)
async def test_the_bearer_hop(answer: int | BaseException, expect: tuple[int, dict[str, Any]]) -> None:
    assert await readiness(_Up(answer), _Keys(True)) == expect


async def test_unverifiable_keys_are_not_ready_and_the_reason_text_stays_inside() -> None:
    code, body = await readiness(_Up(200), _Keys(False))
    assert (code, body) == (503, {"status": "not ready", "access_keys": "unverifiable"})


async def test_no_key_probe_means_the_hop_alone_decides() -> None:
    assert (await readiness(_Up(200)))[0] == 200
