"""The two layers of "a user", joined, and the guards that keep an administrator from locking out.

  a sign-in directory  -> WHO CAN SIGN IN   (`MemberDirectory`, e.g. an identity proxy's allow-list)
  a role store         -> WHAT THEY MAY DO  (`UserStore`, the consumer's role table)

A person needs BOTH to be useful: the directory gets them through the door, the role decides what
they can touch. One flat list without that distinction is how an administrator comes to believe
they revoked someone when they only changed what that person could click.

The guards live HERE, not in a router, because they are policy rather than transport, and they must
hold no matter which surface calls them. Both refuse an unrecoverable state: the last owner losing
the owner role, and an administrator revoking their OWN sign-in (the fix would sit behind the very
door they just closed).

Pure: no I/O of its own, no web framework. The store and the directory are protocols the consumer
satisfies (`store.AuthStore`, `directory.AccessPolicyDirectory`).
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Protocol, runtime_checkable

from .principal import Role
from .roles import DEFAULT_ROLE

log: logging.Logger = logging.getLogger(__name__)


class DirectoryError(RuntimeError):
    """The sign-in directory refused or was unreachable. Carries a caller-safe message (never a
    credential)."""


class GuardViolation(Exception):
    """A refusal that protects the administrator from an unrecoverable state."""


@runtime_checkable
class MemberDirectory(Protocol):
    """Who may sign in. Every write is idempotent and returns the member list after it."""

    @property
    def configured(self) -> bool: ...
    async def list_members(self) -> list[str]: ...
    async def add_member(self, email: str) -> list[str]: ...
    async def remove_member(self, email: str) -> list[str]: ...


class UserStore(Protocol):
    """The role table: one row per email (`email`, `role`, optional `note` / `granted_by`)."""

    async def list_users(self) -> list[dict[str, Any]]: ...
    async def upsert_user(self, *, email: str, role: str, note: str | None, granted_by: str | None) -> None: ...
    async def delete_user(self, email: str) -> None: ...
    async def count_owners(self) -> int: ...


@dataclasses.dataclass(frozen=True, slots=True)
class UserRow:
    """One person in the joined view."""

    email: str
    role: str
    can_sign_in: bool  # present in the directory (False when the directory could not be read)
    note: str | None = None
    granted_by: str | None = None
    source: str = "db"  # db | access-only


def normalize(email: str) -> str:
    """The one email spelling every layer stores and compares."""
    return email.strip().lower()


def _configured(directory: MemberDirectory | None) -> bool:
    return directory is not None and directory.configured


async def list_users(
    store: UserStore, directory: MemberDirectory | None, *, default: Role = DEFAULT_ROLE
) -> dict[str, Any]:
    """The joined view. Directory-only identities are shown explicitly: they CAN sign in and will get
    the `default` role, which is exactly what an administrator needs to notice.

    An unreadable directory degrades LOUDLY to read-only (`directory_ok` False, `directory_error`
    the reason, a WARNING) rather than rendering an empty list that reads as "nobody can sign in".
    """
    rows = {r["email"]: r for r in await store.list_users()}
    members: list[str] = []
    directory_ok, directory_error = False, None
    if directory is not None and directory.configured:
        try:
            members = await directory.list_members()
            directory_ok = True
        except DirectoryError as e:
            directory_error = str(e)
            log.warning("sign-in directory unavailable: %s", e)

    out: list[UserRow] = []
    for email in sorted(set(rows) | set(members)):
        r = rows.get(email) or {}
        out.append(
            UserRow(
                email=email,
                role=r.get("role") or default.value,
                can_sign_in=(email in members) if directory_ok else False,
                note=r.get("note"),
                granted_by=r.get("granted_by"),
                source="db" if email in rows else "access-only",
            )
        )
    return {
        "users": [dataclasses.asdict(u) for u in out],
        "directory_ok": directory_ok,
        "directory_error": directory_error,
        "directory_configured": _configured(directory),
        "default_role_for_unmapped": default.value,
    }


def _role(role: str) -> str:
    """The role's canonical value, or ValueError naming the known ones: a typo stored in the role
    table would be read back as no known role and fall to the default -- a silent demotion."""
    try:
        return Role(role.strip().lower()).value
    except ValueError:
        raise ValueError(f"unknown role {role!r}; known: {', '.join(r.value for r in Role)}") from None


async def _assert_not_last_owner(store: UserStore, email: str) -> None:
    current = {u["email"]: u["role"] for u in await store.list_users()}
    if current.get(email) == Role.OWNER.value and await store.count_owners() <= 1:
        raise GuardViolation("refusing to change the last owner — grant another owner first")


async def add_user(
    store: UserStore, directory: MemberDirectory | None, *, email: str, role: str, note: str | None, actor: str | None
) -> dict[str, Any]:
    """Grant BOTH layers in one action: let them in, and say what they may do. An upsert: on an
    existing row it changes the role, so it refuses to demote the last owner exactly as `set_role`."""
    email, role = normalize(email), _role(role)
    if role != Role.OWNER.value:
        await _assert_not_last_owner(store, email)
    await store.upsert_user(email=email, role=role, note=note, granted_by=actor)
    signed_in = False
    if directory is not None and directory.configured:
        await directory.add_member(email)
        signed_in = True
    return {"email": email, "role": role, "can_sign_in": signed_in}


async def set_role(store: UserStore, *, email: str, role: str, actor: str | None) -> dict[str, Any]:
    """Change what someone may do. Refuses to demote the last owner."""
    email, role = normalize(email), _role(role)
    if role != Role.OWNER.value:
        await _assert_not_last_owner(store, email)
    await store.upsert_user(email=email, role=role, note=None, granted_by=actor)
    return {"email": email, "role": role}


async def remove_user(
    store: UserStore,
    directory: MemberDirectory | None,
    *,
    email: str,
    actor_email: str | None,
    revoke_sign_in: bool,
    default: Role = DEFAULT_ROLE,
) -> dict[str, Any]:
    """Remove the role, and optionally the sign-in grant. Refuses the last owner, and refuses
    revoking the actor's own sign-in."""
    email = normalize(email)
    await _assert_not_last_owner(store, email)
    if revoke_sign_in and actor_email and email == normalize(actor_email):
        raise GuardViolation("refusing to revoke your own sign-in access")

    await store.delete_user(email)
    revoked = False
    if revoke_sign_in and directory is not None and directory.configured:
        await directory.remove_member(email)  # the directory refuses an empty allow-list
        revoked = True
    return {
        "email": email,
        "role_removed": True,
        "sign_in_revoked": revoked,
        "falls_back_to": default.value if not revoked else None,
    }
