"""Resolving an authenticated email to a Role, and the two configuration parsers.

TWO SOURCES, ordered: a MANAGED map (a table the consumer edits at runtime, handed in with
`set_db_roles`) over an immutable BOOTSTRAP map (configuration). The bootstrap is a lockout guard,
not legacy: if the managed map is empty or unreadable, whoever holds a bootstrap grant can still get
in. Configuration that can lock you out of the thing you use to fix configuration is a trap.

THE FLOOR MATTERS MOST. An identity the proxy authenticated but that has no role anywhere gets
`default` (VIEWER unless the consumer says otherwise), never None: None would fall through to the
ANONYMOUS principal, which may hold MORE than a viewer on a trusted network. Failing to a real
floor beats falling through to an accidental one.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from .principal import Permission, Role

log: logging.Logger = logging.getLogger(__name__)

#: what an authenticated identity gets when nobody has said otherwise
DEFAULT_ROLE = Role.VIEWER


class RoleResolver:
    """The managed map (refreshed by the consumer) over the immutable bootstrap."""

    def __init__(self, bootstrap: Mapping[str, Role], *, default: Role = DEFAULT_ROLE) -> None:
        self._bootstrap = dict(bootstrap)
        self._db: dict[str, Role] = {}
        self.default = default

    def set_db_roles(self, rows: Mapping[str, str]) -> None:
        """Replace the managed map with {email: role name}; an unknown role name is dropped LOUDLY."""
        parsed: dict[str, Role] = {}
        for email, role_name in rows.items():
            try:
                parsed[email.strip().lower()] = Role(role_name.strip().lower())
            except ValueError:
                log.warning("auth: managed role map has unknown role %r for %s", role_name, email)
        self._db = parsed

    def role_for(self, email: str) -> Role:
        """The managed grant, else the bootstrap grant, else the floor."""
        key = (email or "").strip().lower()
        if key in self._db:
            return self._db[key]
        if key in self._bootstrap:
            return self._bootstrap[key]
        log.info("auth: %s has no role assignment -> %s (default)", key, self.default)
        return self.default

    @property
    def known(self) -> dict[str, Role]:
        """Effective assignments, the managed map overriding the bootstrap."""
        return {**self._bootstrap, **self._db}


def parse_permissions(raw: str) -> frozenset[Permission]:
    """'read,write' -> {READ, WRITE}. An unknown name is dropped LOUDLY, never silently granted or
    denied: a typo in configuration must not become a silent policy change."""
    out: set[Permission] = set()
    for part in (raw or "").split(","):
        name = part.strip().lower()
        if not name:
            continue
        try:
            out.add(Permission(name))
        except ValueError:
            log.warning("auth: ignoring unknown permission %r in configuration", name)
    return frozenset(out)


def parse_role_map(raw: str) -> dict[str, Role]:
    """'me@example.test:owner, ops@example.test:operator' -> {email: Role}; an unknown role is
    dropped LOUDLY, a part without ':' is ignored."""
    mapping: dict[str, Role] = {}
    for part in (raw or "").split(","):
        if ":" not in part:
            continue
        email, _, role_name = part.partition(":")
        try:
            mapping[email.strip().lower()] = Role(role_name.strip().lower())
        except ValueError:
            log.warning("auth: ignoring unknown role %r for %s", role_name.strip(), email.strip())
    return mapping


def owners(role_map: Mapping[str, Role]) -> list[str]:
    """The emails a map grants OWNER, sorted: from the BOOTSTRAP map, the break-glass set -- the
    owner grant that survives the managed map being unreadable. A count cannot answer this: two
    mapped viewers read like two owners."""
    return sorted(email for email, role in role_map.items() if role is Role.OWNER)
