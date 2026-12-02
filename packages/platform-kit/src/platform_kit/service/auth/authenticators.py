"""Credential -> Principal. One class per credential type.

The shape is the point. A middleware that branched `if jwt ... elif api_key ...` would have to be
EDITED to add a third credential (a service token, mTLS, a signed webhook): open/closed violated on
the file most dangerous to churn. Here each credential is an `Authenticator`; the chain is data, and
adding one is a class plus a line in the consumer's composition root.

Order is the consumer's and matters: the strongest proof of identity goes first. A request carrying
both a valid identity token and the shared machine key is a HUMAN (we know exactly who), not an
anonymous service.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from .principal import Principal, Role

log: logging.Logger = logging.getLogger(__name__)

API_KEY_HEADER = "x-api-key"


@runtime_checkable
class Authenticator(Protocol):
    """Returns a Principal when THIS credential is present and valid, else None.

    Contract: None means "not my credential / not valid" and the chain continues. An authenticator
    NEVER raises for a bad credential (a malformed token is an unauthenticated request, not a 500)
    and never falls back to a weaker identity on its own; that decision belongs to the chain.
    Header names arrive lower-cased.
    """

    name: str

    async def authenticate(self, headers: Mapping[str, str]) -> Principal | None: ...


@runtime_checkable
class TokenVerifier(Protocol):
    """Verify a signed token; return its claims, or None if it is not valid. An implementation
    checks signature, audience and expiry -- a verifier that only decodes is a security hole."""

    async def verify(self, token: str) -> dict[str, Any] | None: ...


def fingerprint(key: str) -> str:
    """A short, stable, NON-REVERSIBLE label for a key: twelve hex characters of sha256, enough to
    tell two keys apart and useless for recovering either. Rotation has to talk about keys (which
    one a caller used, which are still accepted) without ever carrying the value. FROZEN: the
    labels are logged and paged on, so continuity beats any other hash choice. Empty -> empty."""
    return hashlib.sha256(key.encode()).hexdigest()[:12] if key else ""


class KeyUsage:
    """Which accepted key fingerprints have actually been presented, and when.

    This is what makes retirement safe: an old key is retired when its last-seen goes cold -- an
    observation, not a belief. IN-MEMORY HOT PATH: `note` runs on every authenticated machine
    request, so it is one dict write and never touches a database. A process-local view resets on
    every deploy, so a consumer that decides retirements folds `seen_at()` / `drain_hits()` into a
    durable ledger periodically and reads THAT. Nothing here is a secret; fingerprints are one-way.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._hits: dict[str, int] = {}

    def note(self, fp: str) -> None:
        """One presentation of the key with fingerprint `fp`."""
        self._seen[fp] = self._clock()
        self._hits[fp] = self._hits.get(fp, 0) + 1

    def snapshot(self) -> dict[str, int]:
        """{fingerprint: seconds since last use}. Absent = never seen by THIS process."""
        now = self._clock()
        return {fp: int(now - ts) for fp, ts in sorted(self._seen.items())}

    def drain_hits(self) -> dict[str, int]:
        """Hit counts since the last drain, and reset: the DELTA, so a flush can accumulate.

        Reset here, not after a successful write: a lost flush costs a few counts in a number nobody
        gates on, while retrying risks double-counting on every partial failure. The last-seen time,
        which retirement is decided on, is idempotent under replay."""
        out, self._hits = self._hits, {}
        return out

    def seen_at(self) -> dict[str, float]:
        """{fingerprint: unix time of last use}, absolute, for writing down."""
        return dict(self._seen)

    def clear(self) -> None:
        """Forget everything (tests)."""
        self._seen.clear()
        self._hits.clear()


#: the process's view, so a posture page can read it without threading it through the chain
KEY_USAGE = KeyUsage()


class ApiKeyAuthenticator:
    """The MACHINE credential: schedulers, timers, internal self-calls -- callers that never pass an
    identity proxy, so a shared secret is the proof available to them. Granted Role.SERVICE (read +
    write, never admin).

    It accepts a SET of keys (the primary plus `also_accept`), all valid at once, so rotation is
    three independent steps with no flag day: add the new key, move callers at leisure, retire the
    old one once the usage ledger proves nobody presents it. Keys are named in logs by
    `fingerprint`, never by value. Every candidate is compared (constant-time), so neither which
    key matched nor how many are accepted shows in the response time.
    """

    def __init__(
        self,
        key: str,
        *,
        caller: str = "service",
        also_accept: tuple[str, ...] = (),
        header: str = API_KEY_HEADER,
        name: str = "api_key",
        usage: KeyUsage | None = None,
    ) -> None:
        self.name = name
        # dict keeps insertion order: the primary is tried first, and duplicates collapse
        self._keys: dict[str, str] = {}
        for k in (key, *also_accept):
            if k:
                self._keys.setdefault(k, fingerprint(k))
        self._caller = caller
        self._header = header.lower()
        self._usage = KEY_USAGE if usage is None else usage

    @property
    def fingerprints(self) -> tuple[str, ...]:
        """Which keys this service accepts, safe to print."""
        return tuple(self._keys.values())

    async def authenticate(self, headers: Mapping[str, str]) -> Principal | None:
        """A SERVICE machine principal when the header carries an accepted key."""
        if not self._keys:  # none configured = this credential is not in play
            return None
        presented = headers.get(self._header) or ""
        if not presented:
            return None
        matched = [fp for key, fp in self._keys.items() if hmac.compare_digest(presented, key)]
        if matched:
            self._usage.note(matched[0])
            return Principal.machine(self._caller, Role.SERVICE, auth_method=self.name)
        log.warning(
            "auth: api key presented but INVALID (accepted fingerprints: %s)",
            ", ".join(self._keys.values()) or "none",
        )
        return None


class JwtAuthenticator:
    """The HUMAN credential: an identity proxy signs a token into `header` on every request that
    passes its policy, and the origin verifies it (`verifier`, injected, so this class and its
    tests never import a JWT library or touch the network). A caller that did not come through the
    proxy has no token it can forge.

    `role_for_email` maps the verified email to a Role; None means "authenticated, but granted
    nothing here" and the chain continues (a resolver with a floor role, `roles.RoleResolver`,
    never answers None)."""

    def __init__(
        self,
        verifier: TokenVerifier,
        role_for_email: Callable[[str], Role | None],
        *,
        header: str,
        name: str = "jwt",
    ) -> None:
        self.name = name
        self._verifier = verifier
        self._role_for_email = role_for_email
        self._header = header.lower()

    async def authenticate(self, headers: Mapping[str, str]) -> Principal | None:
        """A HUMAN principal when the header carries a token the verifier accepts."""
        token = headers.get(self._header) or ""
        if not token:
            return None
        claims = await self._verifier.verify(token)
        if claims is None:
            return None
        email = str(claims.get("email") or "").strip().lower()
        if not email:
            log.warning("auth: identity token verified but carried no email claim")
            return None
        role = self._role_for_email(email)
        if role is None:
            log.warning("auth: identity %s has no role mapping", email)
            return None
        return Principal.human(email, role, auth_method=self.name)


async def authenticate(
    headers: Mapping[str, str],
    chain: tuple[Authenticator, ...],
    anonymous: Principal,
) -> Principal:
    """Run the chain in order; the first match wins. Falls back to the ANONYMOUS principal, whose
    permissions are configured -- so 'no credential' is an explicit posture, not an implicit grant.
    An authenticator that RAISES is logged and skipped: a broken one must not 500 the request or,
    worse, escalate it."""
    lowered = {k.lower(): v for k, v in headers.items()}
    for authenticator in chain:
        try:
            principal = await authenticator.authenticate(lowered)
        except Exception:
            log.exception("auth: authenticator %s raised; treating as no-match", authenticator.name)
            continue
        if principal is not None:
            return principal
    return anonymous
