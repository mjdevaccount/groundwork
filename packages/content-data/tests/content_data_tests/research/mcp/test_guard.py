"""routers.guard at the ASGI level: what never reaches the app, and what is stamped.

The end-to-end refusals (every forged assertion) are in test_app.py; these pin the scope handling
a real HTTP client cannot reach."""

from __future__ import annotations

from typing import Any

from starlette.types import Message, Receive, Scope, Send

from content_data.research.mcp.routers.guard import ACCESS_HEADER, AccessGuard


class _App:
    def __init__(self) -> None:
        self.scopes: list[Scope] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scopes.append(scope)


class _Verifier:
    def __init__(self, claims: dict[str, Any] | None) -> None:
        self.claims = claims
        self.seen: list[str] = []

    async def verify(self, token: str) -> dict[str, Any] | None:
        self.seen.append(token)
        return self.claims


def _http(path: str, method: str = "POST", token: str | None = None) -> Scope:
    headers = [(ACCESS_HEADER.encode(), token.encode())] if token else []
    return {"type": "http", "path": path, "method": method, "headers": headers}


async def _run(guard: AccessGuard, scope: Scope) -> list[Message]:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        sent.append(message)

    await guard(scope, receive, send)
    return sent


async def test_a_websocket_is_never_served_nor_passed_through() -> None:
    app, v = _App(), _Verifier({"common_name": "x"})
    scope: Scope = {"type": "websocket", "path": "/mcp", "headers": []}
    assert await _run(AccessGuard(app, v, {}), scope) == []
    assert app.scopes == []
    assert v.seen == []


async def test_lifespan_passes_through_unchecked() -> None:
    app = _App()
    await _run(AccessGuard(app, _Verifier(None), {}), {"type": "lifespan"})
    assert app.scopes == [{"type": "lifespan"}]


async def test_a_refused_token_is_403_and_the_app_never_runs() -> None:
    app = _App()
    sent = await _run(AccessGuard(app, _Verifier(None), {}), _http("/mcp", token="t"))
    assert sent[0]["status"] == 403
    assert app.scopes == []


async def test_no_token_is_403_without_asking_the_verifier() -> None:
    app, v = _App(), _Verifier({"common_name": "x"})
    sent = await _run(AccessGuard(app, v, {}), _http("/mcp"))
    assert sent[0]["status"] == 403
    assert v.seen == []


async def test_an_admitted_token_stamps_the_mapped_caller() -> None:
    app = _App()
    guard = AccessGuard(app, _Verifier({"common_name": "id.access"}), {"id.access": "ws"})
    await _run(guard, _http("/mcp", token="t"))
    assert app.scopes[0]["state"]["mcp_caller"] == "mcp:ws"


async def test_open_paths_are_open_for_get_only() -> None:
    app, v = _App(), _Verifier(None)
    guard = AccessGuard(app, v, {})
    await _run(guard, _http("/readyz", method="GET"))
    assert len(app.scopes) == 1
    assert v.seen == []
    assert (await _run(guard, _http("/readyz", method="POST")))[0]["status"] == 403


def test_the_header_is_the_one_platform_kit_names() -> None:
    from platform_kit.service.auth.jwks import CLOUDFLARE_ACCESS_HEADER

    assert ACCESS_HEADER == CLOUDFLARE_ACCESS_HEADER
