"""The MCP endpoint end to end: guard, Host/Origin checks, tools, relay.

The whole ASGI app runs under Starlette's TestClient (lifespan included). The proxy's key set and
the middleware are httpx MockTransports, behind platform-kit's REAL Cloudflare Access verifier, so
the guard and the SDK's host check are exercised as deployed. The guard is proven both ways: it
refuses every bad assertion AND admits a good one.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from structlog.testing import capture_logs

from content_data.research.mcp.domain import bounds
from content_data.research.mcp.domain.identity import build_config, query_hash
from content_data.research.mcp.routers.app import build_app
from content_data.research.mcp.routers.tools import build_server
from content_data.research.mcp.usecases import relay as relay_mod
from content_data.research.mcp.usecases.relay import Relay
from platform_kit.service.auth.jwks import cloudflare_access

TEAM = "https://example-team.cloudflareaccess.com"
AUD = "a" * 64
BEARER = "test-bearer-value-7f3c9e"  # asserted absent from every response and log line
WS_ID = "e369afd5259c6986391d439b269e9426.access"
UNMAPPED_ID = "0123456789abcdef0123456789abcdef.access"
PERSON = "person@example.test"
UPSTREAM = "http://research-middleware.test:9300"
PUBLIC = "research-mcp.example.test"
NAME = "research"

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "k1"
PARKED_ERROR = "engine 'reddit' and 'reddit search' parked: the site refuses this host logged out"


def _jwks(_req: httpx.Request) -> httpx.Response:
    jwk: dict[str, Any] = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
    return httpx.Response(200, json={"keys": [jwk | {"kid": KID}]})


def _claims(**over: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "aud": [AUD],
        "iss": TEAM,
        "iat": now,
        "exp": now + 300,
        "type": "app",
        "common_name": WS_ID,
        "sub": "",
    }
    return base | over


def token(*, key: Any = KEY, **over: Any) -> str:
    return jwt.encode(_claims(**over), key, algorithm="RS256", headers={"kid": KID})


def identity_token(email: str, *, key: Any = KEY) -> str:
    """A person's assertion: an `email` and a user-uuid `sub`, no `common_name`."""
    claims = _claims(email=email, sub="5f0c1d2e-0000-4000-8000-000000000000")
    del claims["common_name"]
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def hs256_with_public_key() -> str:
    """The algorithm-confusion forgery: HS256 keyed with the RSA PUBLIC key's PEM."""
    pem = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    head += "." + _b64(json.dumps(_claims()).encode())
    return head + "." + _b64(hmac.new(pem, head.encode(), hashlib.sha256).digest())


def alg_none() -> str:
    head = _b64(json.dumps({"alg": "none", "kid": KID}).encode())
    return head + "." + _b64(json.dumps(_claims()).encode()) + "."


class Middleware:
    """The middleware: records every call; `mode` picks the answer."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.mode = "ok"

    async def __call__(self, req: httpx.Request) -> httpx.Response:
        auth = req.headers.get("authorization")
        if req.method == "GET":
            self.calls.append({"method": "GET", "path": req.url.path, "auth": auth})
            ok = req.url.path == "/inflight" and auth == "Bearer " + BEARER
            ok = ok and self.mode != "rotated"
            return httpx.Response(200 if ok else 401, json={"inflight": []} if ok else {})
        body = json.loads(req.content)
        self.calls.append({"method": "POST", "path": req.url.path, "auth": auth, "body": body})
        if self.mode == "slow":
            await asyncio.sleep(1.0)
        if self.mode == "502":
            return httpx.Response(502, json={"error": "searxng failed"})
        if self.mode == "parked":
            return httpx.Response(400, json={"error": PARKED_ERROR})
        return httpx.Response(200, json={"query": body.get("query"), "results": [{"title": "t"}]})


class HttpUpstream:
    """The consumer's adapter, minimal: the bearer on every call, transport errors as OSError."""

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    def _client(self, timeout_s: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            base_url=UPSTREAM,
            timeout=timeout_s,
            headers={"Authorization": "Bearer " + BEARER},
        )

    async def post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
        async with self._client(timeout_s) as c:
            r = await c.post(path, json=body)
        data = r.json()
        return r.status_code, data if isinstance(data, dict) else {}

    async def get_status(self, path: str, timeout_s: float) -> int:
        async with self._client(timeout_s) as c:
            return (await c.get(path)).status_code


@pytest.fixture(scope="module")
def middleware() -> Middleware:
    return Middleware()


@pytest.fixture(scope="module")
def client(middleware: Middleware) -> Iterator[TestClient]:
    cfg = build_config(
        upstream=UPSTREAM,
        bearer=BEARER,
        team_domain=TEAM,
        audiences=AUD,
        public_host=PUBLIC,
        clients=f"{WS_ID}=code-ws,{PERSON.upper()}=browser",
    )
    relay = Relay(HttpUpstream(httpx.MockTransport(middleware)))
    keys = cloudflare_access(
        cfg.team_domain, cfg.audiences[0], http=httpx.AsyncClient(transport=httpx.MockTransport(_jwks))
    )
    server = build_server(relay, name=NAME, instructions="Model-free web research.")
    beats: list[int] = []

    async def background() -> None:
        beats.append(1)
        await asyncio.Event().wait()

    app = build_app(cfg, relay, keys, server, keys=keys, background=background, origins=("https://client.example",))
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c
    assert beats == [1]  # the background ran for the app's life and was cancelled at shutdown


@pytest.fixture(autouse=True)
def _reset(middleware: Middleware) -> None:
    middleware.calls.clear()
    middleware.mode = "ok"


INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "t", "version": "0"},
}


def rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    tok: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    h = {
        "Accept": "application/json, text/event-stream",
        "Cf-Access-Jwt-Assertion": tok if tok is not None else token(),
    } | (headers or {})
    msg = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    r = client.post("/mcp", json=msg, headers=h)
    assert BEARER not in r.text
    try:
        return r.status_code, r.json()
    except json.JSONDecodeError:
        return r.status_code, r.text


def call(client: TestClient, name: str, args: dict[str, Any], tok: str | None = None) -> dict[str, Any]:
    code, out = rpc(client, "tools/call", {"name": name, "arguments": args}, tok)
    assert code == 200, out
    result: dict[str, Any] = out["result"]
    return result


# -- the guard, both directions ----------------------------------------------------------------


def test_healthz_is_open(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200


def test_no_assertion_is_403(client: TestClient) -> None:
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/mcp", json=msg).status_code == 403


BAD: list[Any] = [
    pytest.param(lambda: token(aud=["b" * 64]), id="wrong aud"),
    pytest.param(lambda: token(exp=int(time.time()) - 60), id="expired"),
    pytest.param(lambda: token(iss="https://evil.cloudflareaccess.com"), id="wrong issuer"),
    pytest.param(lambda: token(key=OTHER_KEY), id="wrong key"),
    pytest.param(lambda: "not.a.jwt", id="garbage"),
    pytest.param(hs256_with_public_key, id="HS256 keyed with the public key"),
    pytest.param(alg_none, id="alg none"),
    pytest.param(lambda: token(iat=int(time.time()) + 600), id="iat in the future"),
    pytest.param(lambda: identity_token(PERSON, key=OTHER_KEY), id="identity, bad signature"),
]


@pytest.mark.parametrize("tok", BAD)
def test_bad_assertions_are_403(client: TestClient, tok: Callable[[], str]) -> None:
    assert rpc(client, "initialize", INIT, tok=tok())[0] == 403


def test_valid_assertion_is_admitted_under_the_consumers_name(client: TestClient) -> None:
    code, out = rpc(client, "initialize", INIT)
    assert code == 200, out
    assert out["result"]["serverInfo"]["name"] == NAME
    assert out["result"]["instructions"] == "Model-free web research."


def test_guard_covers_post_to_open_paths_and_unknown_paths(client: TestClient) -> None:
    assert client.post("/healthz", json={}).status_code == 403
    assert client.post("/readyz", json={}).status_code == 403
    assert client.get("/anything").status_code == 403


def test_host_allow_list_both_ways(client: TestClient) -> None:
    assert rpc(client, "tools/list", headers={"Host": "evil.example"})[0] == 421
    assert rpc(client, "tools/list", headers={"Host": PUBLIC})[0] == 200


def test_origin_allow_list_both_ways(client: TestClient) -> None:
    assert rpc(client, "tools/list", headers={"Origin": "https://client.example"})[0] == 200
    assert rpc(client, "tools/list", headers={"Origin": f"https://{PUBLIC}"})[0] == 200
    assert rpc(client, "tools/list", headers={"Origin": "https://evil.example"})[0] == 403


def test_get_mcp_is_405(client: TestClient) -> None:
    r = client.get("/mcp", headers={"Cf-Access-Jwt-Assertion": token()})
    assert r.status_code == 405


def test_claim_names_logged_once_per_shape_never_values(client: TestClient) -> None:
    with capture_logs() as logs:
        for _ in range(2):
            rpc(client, "tools/list", tok=identity_token(PERSON))
            rpc(client, "tools/list")
    shapes = [x["names"] for x in logs if x["event"] == "jwt_claim_names"]
    assert len(shapes) <= 2
    assert PERSON not in json.dumps(shapes)


# -- /readyz: the hops, both directions --------------------------------------------------------


def test_readyz_proves_the_bearer_hop(client: TestClient, middleware: Middleware) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200, r.text
    [c] = middleware.calls
    assert (c["method"], c["path"], c["auth"]) == ("GET", "/inflight", "Bearer " + BEARER)


def test_readyz_fails_when_the_middleware_refuses_the_bearer(client: TestClient, middleware: Middleware) -> None:
    middleware.mode = "rotated"
    with capture_logs() as logs:
        r = client.get("/readyz")
    assert (r.status_code, r.json()) == (503, {"status": "not ready", "upstream": 401})
    assert BEARER not in r.text
    assert [x["upstream"] for x in logs if x["event"] == "readyz_failed"] == [401]
    assert client.get("/healthz").status_code == 200  # liveness stays independent


# -- the tools ---------------------------------------------------------------------------------


def test_tools_list_is_exactly_three_without_caller(client: TestClient) -> None:
    code, out = rpc(client, "tools/list")
    assert code == 200, out
    tools = {t["name"]: t for t in out["result"]["tools"]}
    assert set(tools) == {"search", "reddit", "evidence"}
    for t in tools.values():
        assert "caller" not in t["inputSchema"].get("properties", {})
        assert "ctx" not in t["inputSchema"].get("properties", {})


def test_search_sends_bearer_and_mapped_caller(client: TestClient, middleware: Middleware) -> None:
    assert not call(client, "search", {"query": "options volume", "max_results": 3}).get("isError")
    [c] = middleware.calls
    assert (c["path"], c["auth"], c["body"]["caller"], c["body"]["max_results"]) == (
        "/search",
        "Bearer " + BEARER,
        "mcp:code-ws",
        3,
    )
    assert "recency" not in c["body"]  # unset optionals are not forwarded


def test_any_category_engines_and_rank_are_forwarded(client: TestClient, middleware: Middleware) -> None:
    args = {
        "query": "q",
        "category": "social media",
        "engines": ["hackernews", "brave.news"],
        "rank": "newest",
        "max_results": 20,
    }
    call(client, "search", args)
    [c] = middleware.calls
    got = (c["body"]["category"], c["body"]["engines"], c["body"]["rank"], c["body"]["max_results"])
    assert got == ("social media", ["hackernews", "brave.news"], "newest", 20)


def test_a_parked_reddit_call_is_refused_with_the_reason_and_logged(client: TestClient, middleware: Middleware) -> None:
    middleware.mode = "parked"
    with capture_logs() as logs:
        res = call(client, "reddit", {"query": "r/homelab"})
    assert res.get("isError")
    assert "refuses this host" in json.dumps(res)
    [c] = middleware.calls  # it reached the middleware, which ledgers it
    assert c["body"]["engines"] == ["reddit", "reddit search"]
    [line] = [x for x in logs if x["event"] == "tool_call"]
    assert (line["tool"], line["status"]) == ("reddit", 400)


def test_reddit_is_source_order_with_the_sort_token(client: TestClient, middleware: Middleware) -> None:
    call(client, "reddit", {"query": "r/homelab", "sort": "top", "window": "week", "limit": 20})
    [c] = middleware.calls
    got = (c["body"]["query"], c["body"]["rank"], c["body"]["recency"], c["body"]["max_results"])
    assert got == ("r/homelab sort:top", "source", "week", 20)


def test_reddit_without_a_sort_leaves_the_engine_default(client: TestClient, middleware: Middleware) -> None:
    call(client, "reddit", {"query": "home automation"})
    [c] = middleware.calls
    assert c["body"]["query"] == "home automation"
    assert "recency" not in c["body"]


CALLERS: list[Any] = [
    pytest.param(lambda: token(common_name=UNMAPPED_ID), "mcp:01234567", id="unmapped service token"),
    pytest.param(lambda: identity_token("Person@Example.TEST"), "mcp:browser", id="mapped person"),
    pytest.param(lambda: identity_token("someone.else@example.test"), "mcp:someone.else", id="unmapped"),
]


@pytest.mark.parametrize(("tok", "caller"), CALLERS)
def test_caller_is_the_verified_identity(
    client: TestClient, middleware: Middleware, tok: Callable[[], str], caller: str
) -> None:
    call(client, "search", {"query": "q"}, tok=tok())
    assert middleware.calls[0]["body"]["caller"] == caller


def test_caller_argument_cannot_override_identity(client: TestClient, middleware: Middleware) -> None:
    call(client, "search", {"query": "q", "caller": "spoofed"})
    assert all(c["body"]["caller"] == "mcp:code-ws" for c in middleware.calls)


def test_evidence_forwards_bounds(client: TestClient, middleware: Middleware) -> None:
    call(client, "evidence", {"query": "q", "k": 4, "fetch_top": 0, "asof": "2026-10-30"})
    [c] = middleware.calls
    got = (c["path"], c["body"]["k"], c["body"]["fetch_top"], c["body"]["asof"], c["body"]["recency"])
    assert got == ("/evidence", 4, 0, "2026-10-30", "week")


OUT_OF_BOUNDS: list[tuple[str, dict[str, Any]]] = [
    ("search", {"query": "q", "max_results": "x"}),
    ("search", {"query": "q", "max_results": 26}),
    ("search", {"query": "q", "rank": "spicy"}),
    ("reddit", {"query": "q", "sort": "best"}),
    ("reddit", {"query": "q", "limit": 26}),
    ("search", {"query": ""}),
    ("search", {"query": "q", "recency": "decade"}),
    ("search", {"query": "q", "engines": [f"e{i}" for i in range(11)]}),
    ("search", {"query": "q", "category": ""}),
    ("evidence", {"query": "q", "k": 13}),
    ("evidence", {"query": "q", "asof": "30/10/2026"}),
]


@pytest.mark.parametrize(("tool", "args"), OUT_OF_BOUNDS)
def test_out_of_bounds_arguments_never_reach_upstream(
    client: TestClient, middleware: Middleware, tool: str, args: dict[str, Any]
) -> None:
    code, out = rpc(client, "tools/call", {"name": tool, "arguments": args})
    assert code != 200 or "error" in out or out["result"].get("isError"), out
    assert middleware.calls == []


def test_upstream_502_is_a_tool_error_with_status(client: TestClient, middleware: Middleware) -> None:
    middleware.mode = "502"
    res = call(client, "search", {"query": "q"})
    assert res.get("isError")
    assert "502" in json.dumps(res)


def test_upstream_timeout_is_a_tool_error(
    client: TestClient, middleware: Middleware, monkeypatch: pytest.MonkeyPatch
) -> None:
    middleware.mode = "slow"
    monkeypatch.setattr(bounds, "SEARCH_TIMEOUT_S", 0.1)
    monkeypatch.setattr(relay_mod, "OVERALL_SLACK_S", 0.1)
    res = call(client, "search", {"query": "q"})
    assert res.get("isError")
    assert "timed out" in json.dumps(res)


def test_logs_name_caller_and_never_carry_bearer_or_query(client: TestClient) -> None:
    with capture_logs() as logs:
        call(client, "search", {"query": "very secret query text"})
    text = json.dumps(logs, default=str)
    assert BEARER not in text
    assert "very secret query text" not in text
    assert any(
        x["event"] == "tool_call"
        and x["caller"] == "mcp:code-ws"
        and x["query_hash"] == query_hash("very secret query text")
        for x in logs
    )
