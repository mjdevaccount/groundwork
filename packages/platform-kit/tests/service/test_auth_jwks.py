"""platform_kit.service.auth.jwks: a real RSA key, a mocked key endpoint, real PyJWT."""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from platform_kit.service.auth import jwks
from platform_kit.service.auth.authenticators import TokenVerifier
from platform_kit.service.auth.jwks import CLOUDFLARE_ACCESS_HEADER, JwksVerifier, _aud_prefix, cloudflare_access

if TYPE_CHECKING:
    import pytest

ISS = "https://team.example.com"
AUD = "aud-1234567890"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_REAL_CLIENT = httpx.AsyncClient
_JWK = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key())), "kid": "k1"}


def _token(kid: str = "k1", **over: Any) -> str:
    claims = {"email": "a@example.test", "aud": AUD, "iss": ISS, "exp": int(time.time()) + 60, **over}
    return jwt.encode(claims, _KEY, algorithm="RS256", headers={"kid": kid})


def _client(status: int = 200, calls: list[int] | None = None) -> httpx.AsyncClient:
    def handle(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(1)
        return httpx.Response(status, json={"keys": [_JWK]})

    return _REAL_CLIENT(transport=httpx.MockTransport(handle))


def _verifier(http: httpx.AsyncClient | None) -> JwksVerifier:
    return JwksVerifier(f"{ISS}/certs", AUD, ISS, http=http)


async def test_a_valid_token_verifies_and_the_key_set_is_cached() -> None:
    calls: list[int] = []
    v = _verifier(_client(calls=calls))
    assert isinstance(v, TokenVerifier) and v.configured
    claims = await v.verify(_token())
    assert claims is not None and claims["email"] == "a@example.test"
    assert await v.verify(_token()) is not None and len(calls) == 1
    assert await v.probe() == (True, "")


async def test_wrong_audience_is_named_and_other_failures_are_classed(caplog) -> None:
    v = _verifier(_client())
    with caplog.at_level(logging.INFO):
        assert await v.verify(_token(aud="other-app-xyz")) is None
        assert await v.verify(_token(exp=int(time.time()) - 600)) is None
        assert await v.verify(_token(kid="nope")) is None
    assert "token aud=other-ap" in caplog.text and "expected aud=aud-1234" in caplog.text
    assert "(ExpiredSignatureError)" in caplog.text and "no JWKS key for kid=nope" in caplog.text


async def test_a_failed_refresh_serves_the_stale_set_and_probe_says_so(caplog) -> None:
    v = _verifier(_client())
    assert await v.verify(_token()) is not None
    v._http = _client(status=404)
    v._fetched_at = time.monotonic() - v._ttl_s - 1  # due (0.0 is not: a fresh host's clock is near 0)
    with caplog.at_level(logging.ERROR):
        assert await v.verify(_token()) is not None  # stale keys still verify
    ok, why = await v.probe()
    assert not ok and why.startswith("HTTPStatusError") and "JWKS fetch failed" in caplog.text


async def test_no_key_set_ever_fetched_verifies_nothing() -> None:
    v = _verifier(_client(status=500))
    assert await v.verify(_token()) is None
    v._jwks, v._fetched_at, v._last_ok, v._last_error = {"keys": []}, time.monotonic(), False, ""
    assert await v.probe() == (False, "JWKS unreachable")  # a fresh set, a failure with no words


async def test_an_unconfigured_verifier_verifies_nothing() -> None:
    v = JwksVerifier("", AUD, ISS)
    assert not v.configured and await v.verify(_token()) is None and await v.probe() == (False, "not configured")


async def test_without_an_injected_client_it_opens_and_closes_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[httpx.AsyncClient] = []

    def factory(**kw: Any) -> httpx.AsyncClient:
        made.append(_client())
        assert kw == {"timeout": jwks.JWKS_TIMEOUT_S}
        return made[-1]

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    assert await _verifier(None).verify(_token()) is not None
    assert made and made[0].is_closed


def test_aud_prefix_never_raises() -> None:
    assert _aud_prefix("not-a-token") == "?"
    assert _aud_prefix(_token(aud=["listed-aud", "x"])) == "listed-a"
    assert _aud_prefix(_token(aud="")) == "?"


def test_cloudflare_access_adapter() -> None:
    v = cloudflare_access("https://team.example.com/", AUD)
    assert v.certs_url == "https://team.example.com/cdn-cgi/access/certs" and v.configured
    assert not cloudflare_access("", AUD).configured and CLOUDFLARE_ACCESS_HEADER == "cf-access-jwt-assertion"
