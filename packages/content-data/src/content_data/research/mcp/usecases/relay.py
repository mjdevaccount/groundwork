"""The gated upstream call every tool makes, and its one log line.

GATED: at most `max_in_flight` calls reach the middleware at once (it has no concurrency cap of its
own); a call that cannot get a slot within `busy_wait_s` is refused as busy, never queued forever.

TELEMETRY: one structured line per call -- `tool_call caller tool status latency_ms query_hash` --
never the query text (the ledger's own privacy rule) and never the bearer. A refusal the middleware
makes (a parked engine, a bad category) still passes through here, so it still gets its line; the
middleware writes the ledger row.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Protocol

import structlog

from content_data.research.mcp.domain.bounds import BUSY_WAIT_S, MAX_IN_FLIGHT
from content_data.research.mcp.domain.identity import query_hash

log: Any = structlog.get_logger("research_mcp")

#: Seconds past the HTTP timeout before the whole call is abandoned (an HTTP client times each
#: phase, not the total).
OVERALL_SLACK_S = 5.0


class Upstream(Protocol):
    """The middleware. Transport failures leave as `TimeoutError` / `ConnectionError` (OSError),
    so the relay's error mapping names no HTTP library."""

    async def post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
        """(status, JSON object body) of a POST; a non-object body reads as {}."""
        ...

    async def get_status(self, path: str, timeout_s: float) -> int:
        """Status of an authenticated GET; the body is never read back to a caller."""
        ...


class RelayError(Exception):
    """A call that did not produce the middleware's 200: the message is what the MCP client sees."""


class Relay:
    """Every tool's one way upstream: gated, timed, logged."""

    def __init__(
        self,
        upstream: Upstream,
        *,
        max_in_flight: int = MAX_IN_FLIGHT,
        busy_wait_s: float = BUSY_WAIT_S,
    ) -> None:
        self.upstream = upstream
        self._gate = asyncio.Semaphore(max_in_flight)
        self._max = max_in_flight
        self._busy_wait_s = busy_wait_s

    async def call(self, caller: str, tool: str, path: str, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        """POST `body` (unset optionals dropped, `caller` stamped) to `path`; the reply on 200."""
        if not caller:  # the guard sets it; absent means the guard did not run -- refuse
            raise RelayError("unauthenticated")
        body = {k: v for k, v in body.items() if v is not None} | {"caller": caller}
        t0 = time.monotonic()
        status: int | str = "error"
        try:
            try:
                await asyncio.wait_for(self._gate.acquire(), self._busy_wait_s)
            except TimeoutError:
                status = "busy"
                raise RelayError(f"research-mcp busy: {self._max} calls in flight") from None
            try:
                status, data = await asyncio.wait_for(
                    self.upstream.post(path, body, timeout_s), timeout_s + OVERALL_SLACK_S
                )
            except TimeoutError:
                status = "timeout"
                raise RelayError(f"upstream {path} timed out after {timeout_s:.0f}s") from None
            except OSError as e:
                status = "unreachable"
                raise RelayError(f"upstream {path} unreachable: {type(e).__name__}") from None
            finally:
                self._gate.release()
            if status != 200:
                raise RelayError(f"upstream {path} returned {status}: {data.get('error', '')}"[:300])
            return data
        finally:
            log.info(
                "tool_call",
                caller=caller,
                tool=tool,
                status=status,
                latency_ms=int((time.monotonic() - t0) * 1000),
                query_hash=query_hash(str(body.get("query", ""))),
            )
