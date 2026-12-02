"""users: the joined view and the two lockout guards, over a fake store and directory."""

from __future__ import annotations

from typing import Any

import pytest

from platform_kit.service.auth.principal import Role
from platform_kit.service.auth.users import (
    DirectoryError,
    GuardViolation,
    MemberDirectory,
    add_user,
    list_users,
    remove_user,
    set_role,
)


class Store:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = {r["email"]: dict(r) for r in rows}

    async def list_users(self) -> list[dict[str, Any]]:
        return [self.rows[e] for e in sorted(self.rows)]

    async def upsert_user(self, *, email: str, role: str, note: str | None, granted_by: str | None) -> None:
        self.rows[email] = {"email": email, "role": role, "note": note, "granted_by": granted_by}

    async def delete_user(self, email: str) -> None:
        self.rows.pop(email, None)

    async def count_owners(self) -> int:
        return sum(1 for r in self.rows.values() if r["role"] == "owner")


class Directory:
    def __init__(self, members: list[str], *, fail: bool = False, configured: bool = True) -> None:
        self.members, self.fail, self._configured = list(members), fail, configured

    @property
    def configured(self) -> bool:
        return self._configured

    async def list_members(self) -> list[str]:
        if self.fail:
            raise DirectoryError("directory down")
        return list(self.members)

    async def add_member(self, email: str) -> list[str]:
        if email not in self.members:
            self.members.append(email)
        return self.members

    async def remove_member(self, email: str) -> list[str]:
        self.members = [m for m in self.members if m != email]
        return self.members


OWNER = {"email": "boss@example.test", "role": "owner", "note": None, "granted_by": None}


def test_the_fake_directory_is_a_member_directory() -> None:
    assert isinstance(Directory([]), MemberDirectory)


async def test_the_joined_view_shows_directory_only_identities_with_the_default_role() -> None:
    out = await list_users(Store([OWNER]), Directory(["boss@example.test", "ghost@example.test"]))
    users = {u["email"]: u for u in out["users"]}
    assert users["ghost@example.test"] == {
        "email": "ghost@example.test", "role": "viewer", "can_sign_in": True,
        "note": None, "granted_by": None, "source": "access-only",
    }  # fmt: skip
    assert users["boss@example.test"]["source"] == "db" and users["boss@example.test"]["can_sign_in"]
    assert out["directory_ok"] and out["directory_configured"] and out["default_role_for_unmapped"] == "viewer"


async def test_an_unreadable_directory_degrades_loudly_never_to_an_empty_sign_in_list(
    caplog: pytest.LogCaptureFixture,
) -> None:
    out = await list_users(Store([OWNER]), Directory([], fail=True), default=Role.OPERATOR)
    assert out["directory_ok"] is False and out["directory_error"] == "directory down"
    assert out["users"][0]["can_sign_in"] is False and out["default_role_for_unmapped"] == "operator"
    assert "sign-in directory unavailable" in caplog.text


async def test_no_directory_or_an_unconfigured_one_is_not_configured() -> None:
    assert (await list_users(Store([]), None))["directory_configured"] is False
    out = await list_users(Store([OWNER]), Directory(["x@example.test"], configured=False))
    assert out["directory_configured"] is False and [u["email"] for u in out["users"]] == ["boss@example.test"]


async def test_the_last_owner_cannot_be_demoted_but_a_second_owner_unlocks_it() -> None:
    store = Store([OWNER])
    with pytest.raises(GuardViolation, match="last owner"):
        await set_role(store, email="Boss@Example.test ", role="viewer", actor="boss@example.test")
    await set_role(store, email="two@example.test", role="owner", actor="boss@example.test")
    assert await set_role(store, email="boss@example.test", role="viewer", actor="two@example.test") == {
        "email": "boss@example.test", "role": "viewer"}  # fmt: skip


async def test_remove_refuses_the_last_owner_and_the_actors_own_sign_in() -> None:
    with pytest.raises(GuardViolation, match="last owner"):
        await remove_user(
            Store([OWNER]), Directory([]), email="boss@example.test", actor_email=None, revoke_sign_in=False
        )
    store = Store([OWNER, {"email": "op@example.test", "role": "operator"}])
    with pytest.raises(GuardViolation, match="your own sign-in"):
        await remove_user(
            store, Directory([]), email="op@example.test", actor_email=" OP@example.test", revoke_sign_in=True
        )
    assert "op@example.test" in store.rows  # refused before anything was deleted


async def test_remove_drops_the_role_and_optionally_the_sign_in() -> None:
    store = Store([OWNER, {"email": "vw@example.test", "role": "viewer"}])
    d = Directory(["boss@example.test", "vw@example.test"])
    out = await remove_user(store, d, email="vw@example.test", actor_email="boss@example.test", revoke_sign_in=True)
    assert out == {"email": "vw@example.test", "role_removed": True, "sign_in_revoked": True, "falls_back_to": None}
    assert d.members == ["boss@example.test"] and "vw@example.test" not in store.rows

    store.rows["vw@example.test"] = {"email": "vw@example.test", "role": "viewer"}
    out = await remove_user(store, None, email="vw@example.test", actor_email=None, revoke_sign_in=True)
    assert out["sign_in_revoked"] is False and out["falls_back_to"] == "viewer"


async def test_add_grants_both_layers_and_normalizes_the_email() -> None:
    store, d = Store([]), Directory([])
    out = await add_user(store, d, email=" New@Example.test", role="operator", note="n", actor="boss@example.test")
    assert out == {"email": "new@example.test", "role": "operator", "can_sign_in": True}
    assert d.members == ["new@example.test"] and store.rows["new@example.test"]["granted_by"] == "boss@example.test"
    assert (await add_user(store, None, email="b@example.test", role="viewer", note=None, actor=None))[
        "can_sign_in"
    ] is False


async def test_add_is_an_upsert_so_it_cannot_demote_the_last_owner_either() -> None:
    store = Store([OWNER])
    with pytest.raises(GuardViolation, match="last owner"):
        await add_user(store, None, email=" BOSS@example.test", role="viewer", note=None, actor=None)
    assert store.rows["boss@example.test"]["role"] == "owner"  # refused before the upsert
    assert (await add_user(store, None, email="boss@example.test", role="OWNER", note=None, actor=None))[
        "role"
    ] == "owner"  # re-granting the same role is not a demotion; the spelling is canonical


async def test_an_unknown_role_is_refused_before_it_reaches_the_table() -> None:
    store = Store([OWNER])
    for call in (
        add_user(store, None, email="x@example.test", role="admin", note=None, actor=None),
        set_role(store, email="boss@example.test", role="ownr", actor=None),
    ):
        with pytest.raises(ValueError, match=r"unknown role .*known: owner, operator"):
            await call
    assert list(store.rows) == ["boss@example.test"]
