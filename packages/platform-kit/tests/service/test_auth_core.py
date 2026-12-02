"""platform_kit.service.auth's pure core: principal, authenticators, roles, target, readiness."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from platform_kit.service.auth.authenticators import (
    KEY_USAGE,
    ApiKeyAuthenticator,
    Authenticator,
    JwtAuthenticator,
    KeyUsage,
    TokenVerifier,
    authenticate,
    fingerprint,
)
from platform_kit.service.auth.principal import Permission, Principal, PrincipalKind, Role, permissions_for
from platform_kit.service.auth.readiness import TERMS, Terms, evaluate, plane_writes
from platform_kit.service.auth.roles import DEFAULT_ROLE, RoleResolver, owners, parse_permissions, parse_role_map
from platform_kit.service.auth.target import TargetPolicy, target_from

R, W, A = Permission.READ, Permission.WRITE, Permission.ADMIN


# -- principal -------------------------------------------------------------------------------------
def test_roles_grant_their_bundles_and_service_never_admin() -> None:
    assert permissions_for(Role.OWNER) == {R, W, A}
    assert permissions_for(Role.OPERATOR) == permissions_for(Role.SERVICE) == {R, W}
    assert permissions_for(Role.VIEWER) == {R}


def test_principal_constructors_and_labels() -> None:
    anon = Principal.anonymous(frozenset({R}))
    assert anon.kind is PrincipalKind.ANONYMOUS and not anon.is_authenticated and anon.label == "anonymous"
    assert anon.can(R) and not anon.can(W)
    human = Principal.human("a@example.test", Role.VIEWER, auth_method="jwt")
    assert human.is_authenticated and human.label == "a@example.test" and human.role is Role.VIEWER
    machine = Principal.machine("cron", auth_method="api_key")
    assert machine.role is Role.SERVICE and machine.can(W) and not machine.can(A)
    assert Principal.machine("cron", auth_method="api_key") == machine  # a value


# -- authenticators --------------------------------------------------------------------------------
def test_fingerprint_is_twelve_hex_and_empty_for_empty() -> None:
    assert fingerprint("k") == "8254c329a928"
    assert fingerprint("") == ""


def test_key_usage_snapshot_drain_and_seen_at() -> None:
    now = [100.0]
    u = KeyUsage(clock=lambda: now[0])
    u.note("aa")
    u.note("aa")
    now[0] = 130.0
    assert u.snapshot() == {"aa": 30} and u.seen_at() == {"aa": 100.0}
    assert u.drain_hits() == {"aa": 2} and u.drain_hits() == {}
    u.clear()
    assert u.snapshot() == {}


async def test_api_key_accepts_every_configured_key_and_notes_its_fingerprint(caplog) -> None:
    usage = KeyUsage()
    auth = ApiKeyAuthenticator("new", also_accept=("old", "", "new"), caller="sched", usage=usage)
    assert auth.fingerprints == (fingerprint("new"), fingerprint("old")) and isinstance(auth, Authenticator)
    p = await auth.authenticate({"x-api-key": "old"})
    assert p == Principal.machine("sched", auth_method="api_key")
    assert set(usage.seen_at()) == {fingerprint("old")}
    assert await auth.authenticate({}) is None
    with caplog.at_level(logging.WARNING):
        assert await auth.authenticate({"x-api-key": "wrong"}) is None
    assert "INVALID" in caplog.text and "wrong" not in caplog.text


async def test_api_key_unset_is_out_of_play_and_logs_none_when_empty() -> None:
    assert await ApiKeyAuthenticator("").authenticate({"x-api-key": "x"}) is None


async def test_api_key_custom_header_and_default_usage() -> None:
    KEY_USAGE.clear()
    auth = ApiKeyAuthenticator("k", header="X-Token", name="token")
    p = await auth.authenticate({"x-token": "k"})
    assert p is not None and p.auth_method == "token" and fingerprint("k") in KEY_USAGE.seen_at()
    KEY_USAGE.clear()


class _Verifier:
    def __init__(self, claims: dict[str, Any] | None) -> None:
        self.claims = claims

    async def verify(self, token: str) -> dict[str, Any] | None:
        return self.claims


async def test_jwt_authenticator_maps_the_email_to_a_human(caplog) -> None:
    v = _Verifier({"email": " A@Example.test "})
    assert isinstance(v, TokenVerifier)
    roles = {"a@example.test": Role.OWNER}
    auth = JwtAuthenticator(v, roles.get, header="Cf-Token", name="proxy")
    assert await auth.authenticate({}) is None
    p = await auth.authenticate({"cf-token": "t"})
    assert p == Principal.human("a@example.test", Role.OWNER, auth_method="proxy")
    v.claims = None
    assert await auth.authenticate({"cf-token": "t"}) is None
    v.claims = {}
    with caplog.at_level(logging.WARNING):
        assert await auth.authenticate({"cf-token": "t"}) is None
        v.claims = {"email": "b@example.test"}
        assert await auth.authenticate({"cf-token": "t"}) is None
    assert "no email claim" in caplog.text and "no role mapping" in caplog.text


class _Raises:
    name = "boom"

    async def authenticate(self, headers: Any) -> Principal | None:
        raise RuntimeError("x")


async def test_chain_first_match_wins_a_raiser_is_skipped_and_none_is_anonymous() -> None:
    anon = Principal.anonymous(frozenset())
    key = ApiKeyAuthenticator("k", usage=KeyUsage())
    got = await authenticate({"X-API-Key": "k"}, (_Raises(), key), anon)
    assert got.kind is PrincipalKind.MACHINE
    assert await authenticate({}, (key,), anon) is anon


# -- roles -----------------------------------------------------------------------------------------
def test_resolver_managed_over_bootstrap_over_floor(caplog) -> None:
    r = RoleResolver({"boot@example.test": Role.OWNER, "both@example.test": Role.VIEWER})
    with caplog.at_level(logging.WARNING):
        r.set_db_roles({"Both@example.test ": "OPERATOR", "bad@example.test": "wizard"})
    assert "wizard" in caplog.text
    assert r.role_for("both@example.test") is Role.OPERATOR
    assert r.role_for("boot@example.test") is Role.OWNER
    assert r.role_for("nobody@example.test") is DEFAULT_ROLE is Role.VIEWER
    assert r.role_for("") is Role.VIEWER
    assert r.known["both@example.test"] is Role.OPERATOR
    assert RoleResolver({}, default=Role.OPERATOR).role_for("x") is Role.OPERATOR


def test_parsers_drop_unknown_names_loudly(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_permissions("read, WRITE,,bogus") == {R, W}
        assert parse_role_map("a@x.test:owner, junk, b@x.test:emperor ,C@x.test:viewer") == {
            "a@x.test": Role.OWNER,
            "c@x.test": Role.VIEWER,
        }
    assert "bogus" in caplog.text and "emperor" in caplog.text
    assert parse_permissions("") == frozenset() and parse_role_map("") == {}
    assert owners({"b@x.test": Role.OWNER, "a@x.test": Role.OWNER, "v@x.test": Role.VIEWER}) == ["a@x.test", "b@x.test"]


# -- target ----------------------------------------------------------------------------------------
def test_target_judges_anonymous_only_and_fingerprints_its_grant() -> None:
    t = TargetPolicy(anonymous_permissions=frozenset({R}), declared=True)
    anon = Principal.anonymous(frozenset({R, W}))
    assert t.would_deny(anon, W) and not t.would_deny(anon, R)
    machine = Principal.machine("m", auth_method="api_key")
    assert t.permissions_for(machine) == machine.permissions and not t.would_deny(machine, W)
    assert t.label == "enforce|anon=read"
    assert TargetPolicy(frozenset()).label == "undeclared(mirroring live: (none))"
    assert len(t.fingerprint()) == 12 and t.fingerprint() != TargetPolicy(frozenset({R})).fingerprint()


def test_target_from_empty_mirrors_and_none_means_nothing() -> None:
    live = frozenset({R, W})
    assert target_from("", live_anonymous=live) == TargetPolicy(live, declared=False)
    assert target_from(" NONE ", live_anonymous=live) == TargetPolicy(frozenset(), declared=True)
    assert target_from("read", live_anonymous=live) == TargetPolicy(frozenset({R}), declared=True)


# -- readiness -------------------------------------------------------------------------------------
_GOOD: dict[str, Any] = {
    "already_enforcing": False,
    "credentials": 2,
    "durable_ok": True,
    "would_deny_total": 0,
    "observed_seconds": 30_000,
    "min_seconds": 21_600,
    "observed_checks": 500,
    "min_checks": 200,
    "attributed_checks": 400,
    "machine_write_paths": ("/admin/run/x",),
    "bootstrap_owners": 1,
    "access_configured": True,
    "access_verified": True,
    "target": TargetPolicy(frozenset({R}), declared=True),
}


def test_ready_only_when_nothing_objects() -> None:
    assert evaluate(**_GOOD).ready and evaluate(**_GOOD).blockers == ()


def test_every_blocker_fires_and_names_its_reason() -> None:
    bad = {
        **_GOOD,
        "already_enforcing": True,
        "credentials": 0,
        "durable_ok": False,
        "would_deny_total": 3,
        "observed_seconds": 5,
        "observed_checks": 7,
        "attributed_checks": 0,
        "machine_write_paths": ("/probe",),
        "bootstrap_owners": 0,
        "access_verified": False,
        "target": TargetPolicy(frozenset({R})),
    }
    v = evaluate(**bad)
    text = "\n".join(v.blockers)
    assert not v.ready and len(v.blockers) == 11
    for needle in ("no target policy declared", "attribution is blind", "cron-plane machine WRITE",
                   "3 request(s) would be denied", "durable ledger is unreadable", "window too short: 5s",
                   "too few checks observed: 7", "no credentials", "no owner in the bootstrap role map",
                   "identity-token verifier is configured but NOT", "already enforcing"):  # fmt: skip
        assert needle in text, needle


def test_terms_put_the_consumers_names_in_the_text() -> None:
    terms = Terms(target_setting="T_ENV", owner_setting="O_ENV", roles_store="roles.t", verifier="Proxy",
                  plane="batch", plane_paths="/jobs/*", plane_prefixes=("/jobs/",), window_hint="wait")  # fmt: skip
    v = evaluate(**{**_GOOD, "target": TargetPolicy(frozenset()), "bootstrap_owners": 0, "access_verified": False,
                    "machine_write_paths": ("/admin/run/x",)}, terms=terms)  # fmt: skip
    text = "\n".join(v.blockers)
    assert "set T_ENV to" in text and "no owner in O_ENV" in text and "repopulate roles.t" in text
    assert "the Proxy verifier" in text and "batch-plane machine WRITE (/jobs/*)" in text and "— wait." in text
    assert plane_writes(("/jobs/a", "/x"), terms.plane_prefixes) == ("/jobs/a",)
    assert plane_writes(("/admin/run/a",)) == ("/admin/run/a",) and TERMS.plane == "cron"


@pytest.mark.parametrize("checks", [0, 5])
def test_attribution_blocker_needs_observed_checks(checks: int) -> None:
    v = evaluate(**{**_GOOD, "observed_checks": checks, "attributed_checks": 0})
    assert any("attribution is blind" in b for b in v.blockers) is (checks > 0)
