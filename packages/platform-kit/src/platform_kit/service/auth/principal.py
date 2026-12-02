"""WHO is calling and WHAT they may do -- the pure core of authorization.

Built for more than one user even when there is one, because auth is expensive to retrofit: every
call site that assumes "the caller is always allowed" becomes a migration later. Nothing here does
I/O, imports a web framework, or knows how a caller proved who they are (that is `authenticators`).
A Principal is a VALUE: two with the same fields are the same caller.
"""

from __future__ import annotations

import dataclasses
import enum


class Permission(enum.StrEnum):
    """What a caller may do. Coarse ON PURPOSE: a permission is a vocabulary the whole system
    shares, so each one must be explainable in a sentence. Fine-grained per-route scopes are the
    classic way these rot into a matrix nobody can reason about."""

    READ = "read"  # every GET
    WRITE = "write"  # operational mutation
    ADMIN = "admin"  # destructive / infrastructural: SQL consoles, job cancel, deploys, backfills


class PrincipalKind(enum.StrEnum):
    HUMAN = "human"  # a person, through an identity proxy's signed token
    MACHINE = "machine"  # schedulers, timers, internal self-calls (a shared secret)
    ANONYMOUS = "anonymous"  # no credential: a posture the deployment configures


class Role(enum.StrEnum):
    """Named permission bundles, so a grant states an INTENT ('this person runs the service')
    rather than enumerating flags at each call site -- which is how grants silently diverge."""

    OWNER = "owner"  # full control, including destructive operations
    OPERATOR = "operator"  # read + write, no infrastructure
    VIEWER = "viewer"  # read-only
    SERVICE = "service"  # machine callers: read + write, no admin (a cron must never deploy)


_ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: frozenset({Permission.READ, Permission.WRITE, Permission.ADMIN}),
    Role.OPERATOR: frozenset({Permission.READ, Permission.WRITE}),
    Role.VIEWER: frozenset({Permission.READ}),
    # SERVICE excludes ADMIN on purpose: a compromised or buggy scheduled job must not be able to
    # run a SQL console or trigger a deploy. Machines get exactly what their work requires.
    Role.SERVICE: frozenset({Permission.READ, Permission.WRITE}),
}


def permissions_for(role: Role) -> frozenset[Permission]:
    """The permissions a role grants."""
    return _ROLE_PERMISSIONS[role]


@dataclasses.dataclass(frozen=True, slots=True)
class Principal:
    """An authenticated (or explicitly anonymous) caller. Immutable: nothing downstream may
    escalate a caller mid-request by mutating it."""

    kind: PrincipalKind
    id: str | None  # an email for a human, a caller name for a machine, None when anonymous
    permissions: frozenset[Permission]
    role: Role | None = None
    auth_method: str | None = None  # the authenticator's `name`, for audit and the posture page

    def can(self, permission: Permission) -> bool:
        """Whether this caller holds `permission`."""
        return permission in self.permissions

    @property
    def is_authenticated(self) -> bool:
        """Anything but the anonymous principal."""
        return self.kind is not PrincipalKind.ANONYMOUS

    @property
    def label(self) -> str:
        """Short, log-safe identity -- never contains a secret."""
        return self.id or self.kind.value

    @classmethod
    def anonymous(cls, permissions: frozenset[Permission]) -> Principal:
        """The unauthenticated caller. Its permissions are CONFIGURED, not assumed: a trusted
        network may grant read + write so turning auth on changes nothing, and the grant can be
        tightened later without touching a call site."""
        return cls(kind=PrincipalKind.ANONYMOUS, id=None, permissions=permissions)

    @classmethod
    def human(cls, email: str, role: Role, *, auth_method: str) -> Principal:
        """A person, with the permissions of `role`."""
        return cls(
            kind=PrincipalKind.HUMAN,
            id=email,
            permissions=permissions_for(role),
            role=role,
            auth_method=auth_method,
        )

    @classmethod
    def machine(cls, name: str, role: Role = Role.SERVICE, *, auth_method: str) -> Principal:
        """A machine caller named `name`, with the permissions of `role` (SERVICE by default)."""
        return cls(
            kind=PrincipalKind.MACHINE,
            id=name,
            permissions=permissions_for(role),
            role=role,
            auth_method=auth_method,
        )
