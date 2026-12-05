"""The endpoint's ASGI app: /healthz, /readyz, POST /mcp, all behind the origin guard.

TRANSPORT: stateless, JSON responses, POST /mcp. DNS-rebinding protection stays ON with an explicit
Host allow-list (domain.identity.allowed_hosts); the SDK default (localhost only) would 421 every
tunnelled request. Origins: the public host plus the consumer's `origins` (a browser-hosted MCP
client) -- the Origin check is browser DNS-rebinding defence, not the fence; the proxy and the
assertion check are.

PROBES: GET /healthz = this process answers (the container healthcheck; it never depends on the
middleware, or an autoheal would restart this for the middleware's outage). GET /readyz = the hops
work (usecases.readiness).

`background` is a coroutine the lifespan runs beside the server for its whole life (a consumer's
readiness-gated heartbeat); it is cancelled at shutdown.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from content_data.research.mcp.domain.identity import McpConfig, allowed_hosts
from content_data.research.mcp.routers.guard import AccessGuard
from content_data.research.mcp.usecases.readiness import Probe, readiness
from content_data.research.mcp.usecases.relay import Relay
from platform_kit.service.auth.authenticators import TokenVerifier

log: Any = structlog.get_logger("research_mcp")


def build_app(
    cfg: McpConfig,
    relay: Relay,
    verifier: TokenVerifier,
    server: MCPServer,
    *,
    keys: Probe | None = None,
    background: Callable[[], Coroutine[Any, Any, None]] | None = None,
    origins: Sequence[str] = (),
) -> AccessGuard:
    """`server` (routers.tools.build_server) mounted at /mcp with the probes, behind the guard."""
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts(cfg),
        allowed_origins=[f"https://{cfg.public_host}", *origins],
    )
    mcp_app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=security,
        streamable_http_path="/mcp",
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with server.session_manager.run():
            task = asyncio.create_task(background()) if background is not None else None
            try:
                yield
            finally:
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def readyz() -> JSONResponse:
        code, body = await readiness(relay.upstream, keys)
        if code != 200:
            log.warning("readyz_failed", **{k: v for k, v in body.items() if k != "status"})
        return JSONResponse(body, status_code=code)

    async def get_not_allowed() -> JSONResponse:
        # Stateless + JSON: a GET would open an SSE stream that never closes; POST only.
        return JSONResponse({"error": "method not allowed"}, status_code=405, headers={"Allow": "POST"})

    # No schema pages: the only callers are MCP clients and probes, and every route is guarded.
    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    app.add_api_route("/healthz", healthz, methods=["GET"], include_in_schema=False)
    app.add_api_route("/readyz", readyz, methods=["GET"], include_in_schema=False)
    app.add_api_route("/mcp", get_not_allowed, methods=["GET", "DELETE"], include_in_schema=False)
    app.mount("/", mcp_app)  # last: the routes above match first
    return AccessGuard(app, verifier, cfg.clients)
