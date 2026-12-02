"""A JWKS-backed identity-token verifier (extra `[auth]`: PyJWT with its crypto backend, and httpx).

An identity proxy signs a per-request JWT with a key it publishes at a JWKS endpoint. Verifying it at
the ORIGIN is what makes an admin rule real: a caller that did not pass the proxy's policy cannot
produce a valid token, because signing needs the proxy's private key -- and UI hiding or edge-only
policies both fail against a caller that reaches the service another way.

`JwksVerifier` is generic (certs URL, audience, issuer); a proxy VENDOR is an adapter that fills
those in (`cloudflare_access`). It satisfies `authenticators.TokenVerifier`, so the authenticator
and its tests never import PyJWT or touch the network.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
import jwt

log: logging.Logger = logging.getLogger(__name__)

#: a proxy rotates its signing keys: cached, but a rotation heals by itself within one TTL
JWKS_TTL_S = 15 * 60
JWKS_TIMEOUT_S = 5.0
#: PINNED, never read from the token: the header is caller-supplied text, and letting it choose the
#: algorithm lets the thing being verified pick how it is verified
ALGORITHMS: tuple[str, ...] = ("RS256",)


def _aud_prefix(token: str) -> str:
    """The first 8 chars of the token's UNVERIFIED aud, for a log line only. Never raises."""
    try:
        aud = jwt.decode(token, options={"verify_signature": False}).get("aud")
        aud = aud[0] if isinstance(aud, list) and aud else aud
        return str(aud)[:8] if aud else "?"
    except Exception:
        return "?"


class JwksVerifier:
    """Verifies signature (the proxy issued it), audience (for THIS application, not another one on
    the same proxy account), issuer, and expiry (a replayed old token fails).

    A failed key refresh serves the STALE key set (a network blip must not sign everyone out) but is
    remembered: `probe()` answers "can we ACTUALLY verify right now?", because 'configured' and
    'working' are different questions -- a wrong certs URL can fail every verification for hours
    while every string is set."""

    def __init__(
        self,
        certs_url: str,
        audience: str,
        issuer: str,
        *,
        http: httpx.AsyncClient | None = None,
        algorithms: tuple[str, ...] = ALGORITHMS,
        ttl_s: float = JWKS_TTL_S,
        timeout_s: float = JWKS_TIMEOUT_S,
    ) -> None:
        self.certs_url = certs_url
        self._audience = audience
        self._issuer = issuer
        self._http = http
        self._algorithms = algorithms
        self._ttl_s = ttl_s
        self._timeout_s = timeout_s
        self._jwks: dict[str, Any] | None = None
        self._fetched_at = 0.0
        self._last_ok: bool | None = None
        self._last_error = ""

    @property
    def configured(self) -> bool:
        """The certs URL, audience and issuer are all set (says nothing about working)."""
        return bool(self.certs_url and self._audience and self._issuer)

    async def _keys(self) -> dict[str, Any] | None:
        if self._jwks is not None and (time.monotonic() - self._fetched_at) < self._ttl_s:
            return self._jwks
        try:
            client = self._http or httpx.AsyncClient(timeout=self._timeout_s)
            try:
                r = await client.get(self.certs_url)
                r.raise_for_status()
                self._jwks = r.json()
                self._fetched_at = time.monotonic()
                self._last_ok, self._last_error = True, ""
            finally:
                if self._http is None:
                    await client.aclose()
        except Exception as e:
            self._last_ok, self._last_error = False, f"{type(e).__name__}: {e}"[:200]
            log.exception("auth: JWKS fetch failed for %s", self.certs_url)
        return self._jwks

    async def probe(self) -> tuple[bool, str]:
        """(verifying, why not): refreshes the key set if due and reports the LAST fetch's outcome.
        Matters most at the moment of enforcement: a broken verifier sends every human to anonymous,
        including whoever would flip it back."""
        if not self.configured:
            return False, "not configured"
        await self._keys()
        if self._last_ok:
            return True, ""
        return False, self._last_error or "JWKS unreachable"

    async def verify(self, token: str) -> dict[str, Any] | None:
        """The claims of a valid token, else None (invalid, expired, wrong audience: unauthenticated)."""
        if not self.configured:
            return None
        jwks = await self._keys()
        if not jwks:
            return None
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key_data = next((k for k in jwks.get("keys", []) if k.get("kid") == kid), None)
            if key_data is None:
                log.warning("auth: no JWKS key for kid=%s (rotation?)", kid)
                return None
            claims: dict[str, Any] = jwt.decode(
                token,
                key=jwt.PyJWK(key_data).key,
                algorithms=list(self._algorithms),
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "aud"]},
            )
            return claims
        except jwt.InvalidAudienceError:
            # A validly signed token for ANOTHER application on the same proxy is a different caller,
            # not a broken verifier: name it. The aud is an app id, not a credential, and the claim is
            # unverified, so only its prefix is logged.
            log.info(
                "auth: identity token rejected (InvalidAudienceError: token aud=%s, expected aud=%s) "
                "-- another application's caller, served as anonymous",
                _aud_prefix(token),
                self._audience[:8],
            )
            return None
        except Exception as e:
            log.info("auth: identity token rejected (%s)", type(e).__name__)
            return None


#: the request header Cloudflare Access signs its token into
CLOUDFLARE_ACCESS_HEADER = "cf-access-jwt-assertion"


def cloudflare_access(team_domain: str, audience: str, *, http: httpx.AsyncClient | None = None) -> JwksVerifier:
    """The Cloudflare Access adapter: `team_domain` is the team's https origin (it is also the
    issuer), the keys are at `<team_domain>/cdn-cgi/access/certs`, and `audience` is the
    application's AUD tag. Unset values give an unconfigured verifier (it verifies nothing)."""
    origin = team_domain.rstrip("/")
    return JwksVerifier(f"{origin}/cdn-cgi/access/certs" if origin else "", audience, origin, http=http)
