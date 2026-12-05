"""The endpoint's origin check: ASGI middleware over every route.

403 unless the request carries a `Cf-Access-Jwt-Assertion` the injected verifier accepts. GET
/healthz and GET /readyz are the only open routes (container healthcheck, blackbox probe); both
answer status only. A websocket or any newer scope type is never served and never passed through
unchecked. That closes the loopback bypass: a request that did not come through the proxy has no
valid assertion.

The verified identity is stamped on `scope["state"]["mcp_caller"]` (domain.identity.caller_for);
the tools read it from there and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import structlog
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from content_data.research.mcp.domain.identity import caller_for
from platform_kit.service.auth.authenticators import TokenVerifier

log: Any = structlog.get_logger("research_mcp")

#: The proxy's assertion header (lowercase: ASGI header names are). Equal to platform-kit's
#: `service.auth.jwks.CLOUDFLARE_ACCESS_HEADER`, restated so this extra needs no JWT library.
ACCESS_HEADER = "cf-access-jwt-assertion"
OPEN_GET_PATHS = frozenset({"/healthz", "/readyz"})
_HEADER = ACCESS_HEADER.encode("latin-1")
#: distinct claim-name sets logged; the proxy issues a handful of shapes
_MAX_SHAPES = 16


class AccessGuard:
    """Refuses (403) every request without a verified assertion; stamps the caller on the rest."""

    def __init__(self, app: ASGIApp, verifier: TokenVerifier, clients: Mapping[str, str]) -> None:
        self.app = app
        self.verifier = verifier
        self.clients = clients
        self._shapes: set[frozenset[str]] = set()

    def _log_shape(self, claims: Mapping[str, object]) -> None:
        """Claim NAMES only, never values, once per distinct shape: a service-token assertion and an
        identity assertion carry different claims, and the first must not hide the other."""
        names = frozenset(claims)
        if names not in self._shapes and len(self._shapes) < _MAX_SHAPES:
            self._shapes.add(names)
            log.info("jwt_claim_names", names=sorted(names))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """The ASGI entry: lifespan passes, http is checked, anything else is dropped."""
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return
        if scope["path"] in OPEN_GET_PATHS and scope["method"] == "GET":
            await self.app(scope, receive, send)
            return
        headers: list[tuple[bytes, bytes]] = scope.get("headers") or []
        token = next((v.decode("latin-1") for k, v in headers if k == _HEADER), "")
        claims: dict[str, Any] | None = None
        if token:
            # The verifier answers None for every refusal and never raises; were it to raise, the
            # request dies as a 500 -- still never a pass.
            claims = await self.verifier.verify(token)
            if claims is None:
                log.info("jwt_refused")
        if claims is None:
            await JSONResponse({"error": "forbidden"}, status_code=403)(scope, receive, send)
            return
        self._log_shape(claims)
        scope.setdefault("state", {})["mcp_caller"] = caller_for(claims, self.clients)
        await self.app(scope, receive, send)
