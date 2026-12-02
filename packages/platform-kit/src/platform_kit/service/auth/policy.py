"""AUTHORIZATION -- "may this caller do this?", declared by the route itself.

    @router.post("/admin/run/{kind}", dependencies=[Depends(requires(Permission.ADMIN))])

The rule travels with what it protects, instead of a middleware holding a path list that every new
exemption must edit (and whose omissions fail OPEN).

ROLLOUT MODE is first-class: `report` records exactly what WOULD be refused while changing nothing,
so the decision to enforce is made from evidence. What is recorded is judged against the TARGET
policy (`target.TargetPolicy`, read from `app.state.auth_target_policy`), never the live one -- see
`target` for why. `install` attaches the principal and the posture to an app; the route
dependencies read them from `app.state` (`auth_mode`, `auth_target_policy`).
"""

from __future__ import annotations

import enum
import hashlib
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from .authenticators import Authenticator, authenticate
from .principal import Permission, Principal, PrincipalKind
from .readiness import TERMS, denial_key, plane_writes
from .target import TargetPolicy

log: logging.Logger = logging.getLogger(__name__)


class AuthMode(enum.StrEnum):
    OFF = "off"  # no checks at all
    REPORT = "report"  # evaluate and record what would be denied; allow everything
    ENFORCE = "enforce"  # deny

    @classmethod
    def parse(cls, raw: str) -> AuthMode:
        """A configured word -> mode. An unknown word reads as REPORT: never silently OFF."""
        try:
            return cls(raw.strip().lower())
        except ValueError:
            return cls.REPORT


class DenialLedger:
    """Tally of would-be denials, and HOW LONG and WHAT we have been watching.

    Readiness needs evidence of having WATCHED: a minimum window, a minimum number of evaluated
    checks, an empty denial set, and a seen credentialed write on the scheduled-writer plane. A
    process-local ledger resets on every deploy, so a consumer drains it (`take_checks`,
    `take_machine_writes`, `take_denials`) into a durable store and judges THAT. Every drain is a
    DELTA since the last one: a store ADDS it, so a restart (which zeroes this process) can never
    make a caller who is still being refused look quiet.
    """

    #: conservative: scheduled machine callers do not appear in a ten-minute window
    MIN_OBSERVE_SECONDS = 6 * 3600
    MIN_CHECKS = 200
    PATHS_MAX = 200
    #: user-agents are caller-controlled free text: an identity HINT in a bounded key space
    UA_MAX = 80

    def __init__(self, cap: int = 200, *, plane_prefixes: tuple[str, ...] = TERMS.plane_prefixes) -> None:
        self._counts: Counter[str] = Counter()
        self._unflushed: Counter[str] = Counter()
        self._detail: dict[str, dict[str, Any]] = {}
        self._cap = cap
        self.plane_prefixes = plane_prefixes
        self._started = time.monotonic()
        self._checks = 0
        self._attributed = 0
        self._machine_writes: set[str] = set()

    def observe(self, *, attributable: bool = False) -> None:
        """Every permission check, allowed or not: the denominator for 'have we watched?'."""
        self._checks += 1
        if attributable:
            self._attributed += 1

    def note_machine_write(self, path: str) -> None:
        """A MACHINE principal passed a WRITE check on `path`: a credentialed caller really can write
        there, observed. Capped, but the cap never drops a scheduled-writer-plane path (readiness
        counts only those, so a set filled by other writes would refuse forever)."""
        if len(self._machine_writes) < self.PATHS_MAX or plane_writes((path,), self.plane_prefixes):
            self._machine_writes.add(path)

    @property
    def machine_writes(self) -> tuple[str, ...]:
        return tuple(sorted(self._machine_writes))

    def take_machine_writes(self) -> list[str]:
        """Drain, for a durable union that survives deploys."""
        out = sorted(self._machine_writes)
        self._machine_writes.clear()
        return out

    def record(
        self,
        *,
        path: str,
        permission: Permission,
        principal: Principal,
        method: str = "",
        client_ip: str = "",
        user_agent: str = "",
    ) -> None:
        """One request the TARGET policy would refuse, keyed by caller as well as route ("POST /x from
        192.0.2.7 (python-httpx), 412 times" names the caller to credential). Bounded by `cap`."""
        ua = (user_agent or "")[: self.UA_MAX]
        key = denial_key(
            path=path,
            method=method,
            permission=str(permission),
            principal_kind=str(principal.kind),
            principal_id=principal.id or "",  # the durable form: `had=anonymous:`
            client_ip=client_ip,
            user_agent=ua,
        )
        if len(self._counts) < self._cap or key in self._counts:
            self._counts[key] += 1
            self._unflushed[key] += 1
            self._detail[key] = {
                "path": path,
                "method": method or "",
                "permission": str(permission),
                "principal_kind": principal.kind.value,
                "principal_id": principal.id,
                "client_ip": client_ip or "",
                "user_agent": ua,
            }

    @property
    def total(self) -> int:
        return sum(self._counts.values())

    @property
    def observed_seconds(self) -> int:
        return int(time.monotonic() - self._started)

    @property
    def checks(self) -> int:
        return self._checks

    @property
    def attributed(self) -> int:
        return self._attributed

    def top(self, n: int = 20) -> list[dict[str, Any]]:
        """The caller columns plus `n`, and `what`/`count`: the SAME shape a durable read returns, so
        a consumer serving whichever is available cannot be broken by the fallback."""
        return [{**self._detail.get(k, {}), "n": c, "what": k, "count": c} for k, c in self._counts.most_common(n)]

    def take_denials(self) -> list[dict[str, Any]]:
        """Drain: the caller columns plus `n` = denials SINCE THE LAST DRAIN, one row per key, for a
        store that ADDS them. A running total would have to be SET (GREATEST), and a restart resets
        the running total to zero, so a caller still being refused would count up from 0 under the
        stored figure and never look recent again. A store write that fails hands the rows back
        through `restore`, so a database outage loses no evidence of who would be refused."""
        out = [{**self._detail[k], "n": c} for k, c in self._unflushed.items() if k in self._detail]
        self._unflushed.clear()
        return out

    def restore(self, rows: list[dict[str, Any]]) -> None:
        """Hand back rows from `take_denials` whose write failed: their counts rejoin the next drain.
        Without it a failed flush drops them for good, and the next flush (with nothing new) reads
        as a clean write: the durable ledger under-counts and says it is complete."""
        for row in rows:
            key = denial_key(
                path=row["path"],
                method=row.get("method") or "",
                permission=str(row["permission"]),
                principal_kind=str(row["principal_kind"]),
                principal_id=row.get("principal_id") or "",
                client_ip=row.get("client_ip") or "",
                user_agent=row.get("user_agent") or "",
            )
            self._detail.setdefault(key, {k: v for k, v in row.items() if k != "n"})
            self._unflushed[key] += int(row.get("n") or 0)

    def watched_enough(self) -> bool:
        return self.observed_seconds >= self.MIN_OBSERVE_SECONDS and self._checks >= self.MIN_CHECKS

    def take_checks(self) -> tuple[int, int]:
        """Drain (checks, attributed) for a durable window; draining keeps repeated flushes exact."""
        n, a = self._checks, self._attributed
        self._checks, self._attributed = 0, 0
        return n, a

    def clear(self) -> None:
        self._counts.clear()
        self._unflushed.clear()
        self._detail.clear()
        self._machine_writes.clear()
        self._started = time.monotonic()
        self._checks = 0
        self._attributed = 0


LEDGER = DenialLedger()


def principal_of(request: Request) -> Principal:
    """The Principal `install` attached. Fails LOUD when missing: a route asking about a caller that
    was never authenticated means the middleware is not installed, and treating that as anonymous
    would be a permission check that quietly does nothing."""
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise RuntimeError("no principal on request — the auth middleware is not installed")
    return principal  # type: ignore[no-any-return]


def caller_hints(request: Request) -> tuple[str, str, str]:
    """(method, peer address, user-agent): enough to NAME a caller. The peer is the DIRECT
    connection; X-Forwarded-For is caller-supplied text, and a breakdown the measured party can
    write is not evidence. Never raises."""
    try:
        client = getattr(request, "client", None)
        return (request.method, getattr(client, "host", "") or "", request.headers.get("user-agent", "") or "")
    except Exception:  # pragma: no cover - defensive
        return ("", "", "")


#: every declaration made in the process, "module:permission" -> routes, filled AT IMPORT by
#: `requires` / `requires_identity` (each `Depends(requires(...))` runs once when its module loads)
_DECLARATIONS: Counter[str] = Counter()


def _declare(key: str) -> None:
    _DECLARATIONS[key] += 1


def _caller_module(depth: int = 2) -> str:
    return str(sys._getframe(depth).f_globals.get("__name__", "?")).rsplit(".", 1)[-1]


def requires(permission: Permission) -> Callable[..., Principal]:
    """A FastAPI dependency asserting the caller holds `permission`, registered in the declared rule
    set (`declared_fingerprint`). Call it from the route's own module: the declaration is keyed by
    the CALLER's module name."""
    _declare(f"{_caller_module()}:{permission}")

    def _dep(request: Request, principal: Annotated[Principal, Depends(principal_of)]) -> Principal:
        method, client_ip, user_agent = caller_hints(request)
        LEDGER.observe(attributable=bool(client_ip or user_agent))
        mode = getattr(request.app.state, "auth_mode", AuthMode.OFF)
        # Ask the TARGET first, independent of the live decision below: what is permitted today but
        # refused post-flip is the whole point of the ledger. No target wired -> the caller's own
        # permissions (the pre-target question); readiness refuses an undeclared target anyway.
        target = getattr(request.app.state, "auth_target_policy", None)
        would_deny = target.would_deny(principal, permission) if target is not None else not principal.can(permission)
        if would_deny:
            LEDGER.record(
                path=request.url.path,
                permission=permission,
                principal=principal,
                method=method,
                client_ip=client_ip,
                user_agent=user_agent,
            )
            if mode is AuthMode.REPORT:
                log.info(
                    "auth: WOULD-DENY %s -> %s %s (needs %s) from %s",
                    principal.label,
                    method,
                    request.url.path,
                    permission,
                    client_ip or "?",
                )
        if principal.can(permission):
            # EVIDENCE: a machine really did write here (recorded on the PASS branch on purpose).
            if principal.kind is PrincipalKind.MACHINE and permission is Permission.WRITE:
                LEDGER.note_machine_write(request.url.path)
            return principal
        if mode is AuthMode.ENFORCE:
            log.warning("auth: DENY %s -> %s (needs %s)", principal.label, request.url.path, permission)
            raise HTTPException(status_code=403, detail=f"requires '{permission}' permission")
        return principal  # OFF / REPORT: allowed, having been counted above

    _dep.__required_permission__ = permission  # type: ignore[attr-defined]
    return _dep


def requires_identity(*, permission: Permission | None = None, allow_machine: bool = False) -> Callable[..., Principal]:
    """FAIL-CLOSED per-user dependency: refuse unless the caller is a KNOWN PERSON, whatever the mode
    (a new per-user route has no legacy callers to protect). 401 for anonymous (the UI's "sign in"),
    403 for a machine (SERVICE holds read + write, but a scheduler has no owner to scope rows to;
    `allow_machine` is for a job that names its owner another way) and for a missing `permission`.
    A MUTATING route still passes `permission=`, or the rollout gate cannot see it. Counts toward
    the observation denominator, never the would-deny ledger: an intentional refusal here must not
    pin the gate red."""
    caller = _caller_module()
    _declare(f"{caller}:identity")
    if permission is not None:
        _declare(f"{caller}:{permission}")

    def _dep(request: Request, principal: Annotated[Principal, Depends(principal_of)]) -> Principal:
        _, client_ip, user_agent = caller_hints(request)
        LEDGER.observe(attributable=bool(client_ip or user_agent))
        if not principal.is_authenticated:
            raise HTTPException(status_code=401, detail="sign-in required")
        if principal.kind is PrincipalKind.MACHINE and not allow_machine:
            log.warning(
                "auth: machine %s hit per-user route %s — refusing (no owner to scope to)",
                principal.label,
                request.url.path,
            )
            raise HTTPException(status_code=403, detail="this surface is per-user; a machine credential has no owner")
        if permission is not None and not principal.can(permission):
            raise HTTPException(status_code=403, detail=f"requires '{permission}' permission")
        return principal

    _dep.__required_permission__ = permission  # type: ignore[attr-defined]
    _dep.__requires_identity__ = True  # type: ignore[attr-defined]
    return _dep


def declared_map() -> dict[str, int]:
    """The declared rule set: how many routes each module protects with each permission."""
    return dict(sorted(_DECLARATIONS.items()))


def declared_fingerprint() -> str:
    """A stable 16-hex hash of the declared rule set, REGISTERED at declaration rather than read
    out of the web framework's internals (which changed shape between releases and once hashed to
    the empty set). Keyed by module + permission: adding, removing or re-classifying a protected
    route changes it; moving code inside a file does not."""
    return hashlib.sha1(json.dumps(declared_map(), sort_keys=True).encode()).hexdigest()[:16]


def install(
    app: FastAPI,
    *,
    chain: tuple[Authenticator, ...],
    anonymous: Principal,
    mode: AuthMode,
    target: TargetPolicy,
) -> None:
    """Attach a Principal to every request and the posture to `app.state` (`auth_mode`,
    `auth_chain`, `anonymous_principal`, `auth_target_policy`). The middleware NEVER rejects:
    establishing identity and deciding access are separate jobs, and only the route knows what it
    needs."""
    app.state.auth_mode = mode
    app.state.auth_chain = chain
    app.state.anonymous_principal = anonymous
    app.state.auth_target_policy = target

    @app.middleware("http")
    async def _attach_principal(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.principal = await authenticate(dict(request.headers), chain, anonymous)
        return await call_next(request)
