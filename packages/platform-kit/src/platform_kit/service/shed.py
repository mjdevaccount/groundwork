"""Shed the run prefix while a planned-maintenance flag is armed: 503, a `Retry-After`, a body that says so.

    app.add_middleware(MaintenanceShed, is_armed=read_flag)     # read_flag() -> (armed, reason)

While the flag is armed, every request under `prefix` (`/admin/run/` by default) is answered
`503 {"status": "degraded_planned", "reason": ...}` instead of executing: a scheduler sees a clean,
retryable "busy" rather than a request that times out while its query queues into the very lock
convoy the window exists to contain. Everything outside the prefix (reads, the UI, the maintenance
endpoints themselves) stays up. The body's `status` is `platform_kit.windmill.shed.SHED_STATUS`, the
word the step retry `SHED_RETRY` is gated on, so the two cannot drift apart.

FAIL-OPEN, AND COUNTED: an `is_armed` that raises sheds nothing (shedding is an optimisation, never a
new failure mode). That is the silent case, so every unreadable read is logged
(`maintenance_shed_flag_unreadable`) and counted on the `ShedStats` the caller passes in
(`unreadable_total`, beside `shed_total`). The service exports both; a flag that has been unreadable
for hours otherwise looks exactly like a flag that is simply off. Caching the read is the callback's business.

PURE ASGI, like `AdminRunTimeline`: no BaseHTTPMiddleware task hop.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from starlette.responses import JSONResponse

from platform_kit.windmill.shed import SHED_STATUS

from .timeline import ADMIN_RUN_PREFIX

#: Seconds a shed answer tells the caller to wait.
RETRY_AFTER_S = 120

IsArmed = Callable[[], Awaitable[tuple[bool, str]]]

_log = structlog.get_logger("platform_kit.service.shed")


@dataclass
class ShedStats:
    """What the shed counted: requests shed, and flag reads that failed (and so shed nothing)."""

    shed_total: int = 0
    unreadable_total: int = 0


class MaintenanceShed:
    """ASGI middleware: 503 every request under `prefix` while `is_armed()` says so."""

    def __init__(
        self,
        app: Any,
        *,
        is_armed: IsArmed,
        prefix: str = ADMIN_RUN_PREFIX,
        retry_after_s: int = RETRY_AFTER_S,
        stats: ShedStats | None = None,
    ) -> None:
        self.app = app
        self.is_armed = is_armed
        self.prefix: str = prefix
        self.retry_after_s: int = retry_after_s
        self.stats: ShedStats = stats if stats is not None else ShedStats()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "") if scope.get("type") == "http" else ""
        if path.startswith(self.prefix):
            try:
                armed, reason = await self.is_armed()
            except Exception as exc:
                self.stats.unreadable_total += 1
                _log.warning("maintenance_shed_flag_unreadable", path=path, error=repr(exc)[:300])
                armed, reason = False, ""
            if armed:
                self.stats.shed_total += 1
                response = JSONResponse(
                    {"status": SHED_STATUS, "reason": reason},
                    status_code=503,
                    headers={"Retry-After": str(self.retry_after_s)},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
