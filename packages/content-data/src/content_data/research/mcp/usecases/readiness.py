"""/readyz: can this endpoint ACTUALLY answer a tool call right now?

Two hops, both of which `tools/list` (what an outside probe usually calls) cannot see, because the
MCP SDK answers it locally:
  1. the middleware accepts our bearer -- one authenticated GET of its `/inflight` (no model, no
     search quota, no ledger row), so a rotated bearer or a broken network turns the probe red;
  2. the proxy's key set is fetchable -- otherwise every assertion fails verification and every
     caller gets a 403 while every string is set ('configured' is not 'working').
Status only, never the upstream body. A consumer's heartbeat should ride the same answer, so a
staleness watcher pages on it from outside the process.
"""

from __future__ import annotations

from typing import Any, Protocol

from content_data.research.mcp.domain.bounds import READY_TIMEOUT_S
from content_data.research.mcp.usecases.relay import Upstream


class Probe(Protocol):
    """A key-set check: (verifying, why not)."""

    async def probe(self) -> tuple[bool, str]:
        """(True, "") when tokens can be verified right now."""
        ...


async def readiness(upstream: Upstream, keys: Probe | None = None) -> tuple[int, dict[str, Any]]:
    """(http status, body): 200 only when the middleware takes our bearer AND the keys verify."""
    try:
        status: int | str = await upstream.get_status("/inflight", READY_TIMEOUT_S)
    except OSError as e:  # TimeoutError and ConnectionError are both OSError
        status = type(e).__name__
    if status != 200:
        return 503, {"status": "not ready", "upstream": status}
    if keys is not None and not (await keys.probe())[0]:
        return 503, {"status": "not ready", "access_keys": "unverifiable"}
    return 200, {"status": "ready"}
