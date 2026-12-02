"""platform_kit.service.auth.policy and anon_watch over a real FastAPI app (no I/O)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated, Any

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from platform_kit.service.auth import anon_watch, policy
from platform_kit.service.auth.authenticators import ApiKeyAuthenticator, KeyUsage
from platform_kit.service.auth.policy import (
    LEDGER,
    AuthMode,
    DenialLedger,
    caller_hints,
    declared_fingerprint,
    declared_map,
    install,
    principal_of,
    requires,
    requires_identity,
)
from platform_kit.service.auth.principal import Permission, Principal, PrincipalKind, Role
from platform_kit.service.auth.readiness import denial_key
from platform_kit.service.auth.target import TargetPolicy

if TYPE_CHECKING:
    from collections.abc import Iterator, MutableMapping


def _client(app: Any, peer: tuple[str, int]) -> TestClient:
    """A TestClient whose requests arrive from `peer`. Set in the ASGI scope rather than through
    `TestClient(client=)`, which the lowest supported Starlette does not take."""

    async def asgi(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        await app({**scope, "client": peer} if scope["type"] == "http" else scope, receive, send)

    return TestClient(asgi)


R, W, A = Permission.READ, Permission.WRITE, Permission.ADMIN
_ADMIN_IDENTITY = requires_identity(permission=A)  # module scope: route annotations resolve here


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    LEDGER.clear()
    anon_watch.ANON_READS.clear()
    yield
    LEDGER.clear()
    anon_watch.ANON_READS.clear()


def _app(mode: AuthMode, *, anon: frozenset[Permission] = frozenset({R, W}), target: TargetPolicy | None = None,
         wire_target: bool = True) -> TestClient:  # fmt: skip
    app = FastAPI()
    chain = (ApiKeyAuthenticator("k", usage=KeyUsage()),)
    install(app, chain=chain, anonymous=Principal.anonymous(anon), mode=mode,
            target=target or TargetPolicy(frozenset({R}), declared=True))  # fmt: skip
    if not wire_target:
        del app.state.auth_target_policy

    @app.post("/admin/run/x", dependencies=[Depends(requires(W))])
    async def run() -> dict[str, str]:
        return {"ok": "1"}

    @app.post("/nuke", dependencies=[Depends(requires(A))])
    async def nuke() -> dict[str, str]:
        return {"ok": "1"}

    @app.get("/mine")
    async def mine(p: Annotated[Principal, Depends(requires_identity(permission=R))]) -> dict[str, Any]:
        return {"id": p.id}

    @app.get("/bots")
    async def bots(p: Annotated[Principal, Depends(requires_identity(allow_machine=True))]) -> dict[str, Any]:
        return {"id": p.id}

    @app.get("/journal")
    async def journal(p: Annotated[Principal, Depends(anon_watch.watches_anonymous("journal"))]) -> dict[str, Any]:
        return {"kind": p.kind.value}

    return _client(app, ("192.0.2.9", 5000))


def test_report_allows_but_records_what_the_target_would_refuse(caplog) -> None:
    c = _app(AuthMode.REPORT)
    with caplog.at_level(logging.INFO):
        assert c.post("/admin/run/x", headers={"user-agent": "ua/1"}).status_code == 200
    assert "WOULD-DENY anonymous -> POST /admin/run/x" in caplog.text
    (row,) = LEDGER.top()
    assert (row["path"], row["method"], row["n"], row["client_ip"], row["user_agent"]) == (
        "/admin/run/x", "POST", 1, "192.0.2.9", "ua/1")  # fmt: skip
    assert row["what"] == denial_key(path="/admin/run/x", method="POST", permission="write",
                                     principal_kind="anonymous", principal_id="",
                                     client_ip="192.0.2.9", user_agent="ua/1")  # fmt: skip
    assert "| had=anonymous: |" in row["what"]  # the durable store's form: one shape, either source
    assert LEDGER.checks == LEDGER.attributed == 1 and LEDGER.total == 1


def test_enforce_denies_and_a_machine_write_is_evidence(caplog) -> None:
    c = _app(AuthMode.ENFORCE, anon=frozenset({R}))
    with caplog.at_level(logging.WARNING):
        r = c.post("/admin/run/x")
    assert r.status_code == 403 and r.json()["detail"] == "requires 'write' permission" and "DENY" in caplog.text
    assert c.post("/admin/run/x", headers={"x-api-key": "k"}).status_code == 200
    assert LEDGER.machine_writes == ("/admin/run/x",)
    assert c.post("/nuke", headers={"x-api-key": "k"}).status_code == 403  # SERVICE never holds ADMIN


def test_off_allows_silently_and_no_target_falls_back_to_the_callers_own_grant() -> None:
    c = _app(AuthMode.OFF, anon=frozenset({R}), wire_target=False)
    assert c.post("/admin/run/x").status_code == 200
    assert LEDGER.total == 1  # judged on the caller's own permissions


def test_requires_identity_401_anonymous_403_machine_and_missing_permission() -> None:
    c = _app(AuthMode.OFF)
    r = c.get("/mine")
    assert r.status_code == 401 and r.json()["detail"] == "sign-in required"
    assert c.get("/mine", headers={"x-api-key": "k"}).status_code == 403
    assert c.get("/bots", headers={"x-api-key": "k"}).json() == {"id": "service"}
    assert LEDGER.total == 0 and LEDGER.checks == 3  # observed, never recorded


def test_requires_identity_refuses_a_human_without_the_permission() -> None:
    app = FastAPI()

    @app.middleware("http")
    async def _human(request: Request, call_next: Any) -> Any:
        request.state.principal = Principal.human("v@example.test", Role.VIEWER, auth_method="jwt")
        return await call_next(request)

    @app.get("/x")
    async def x(p: Annotated[Principal, Depends(_ADMIN_IDENTITY)]) -> dict[str, str]:
        return {}

    assert TestClient(app).get("/x").status_code == 403


def test_principal_of_fails_loud_without_the_middleware() -> None:
    app = FastAPI()

    @app.get("/x")
    async def x(p: Annotated[Principal, Depends(principal_of)]) -> dict[str, str]:
        return {}

    with pytest.raises(RuntimeError, match="not installed"):
        TestClient(app).get("/x")


def test_caller_hints_reads_method_peer_and_agent() -> None:
    app = FastAPI()
    seen: list[tuple[str, str, str]] = []

    @app.get("/x")
    async def x(request: Request) -> dict[str, str]:
        seen.append(caller_hints(request))
        return {}

    _client(app, ("203.0.113.4", 1)).get("/x", headers={"user-agent": "u"})
    assert seen == [("GET", "203.0.113.4", "u")]


def test_declarations_are_keyed_by_the_callers_module_and_fingerprinted() -> None:
    before = declared_fingerprint()
    requires(A)
    requires_identity()
    m = declared_map()
    assert m["test_auth_policy:admin"] >= 1 and m["test_auth_policy:identity"] >= 1
    assert len(before) == 16 and declared_fingerprint() != before


def test_mode_parse_unknown_is_report() -> None:
    assert AuthMode.parse(" Enforce ") is AuthMode.ENFORCE and AuthMode.parse("bogus") is AuthMode.REPORT


def test_ledger_caps_keys_but_never_drops_the_plane_and_drains() -> None:
    led = DenialLedger(cap=1, plane_prefixes=("/admin/run/",))
    anon = Principal.anonymous(frozenset())
    led.record(path="/a", permission=W, principal=anon, user_agent="x" * 200)
    led.record(path="/b", permission=W, principal=anon)
    led.record(path="/a", permission=W, principal=anon, user_agent="x" * 200)
    assert [r["n"] for r in led.take_denials()] == [2] and len(led.top()[0]["user_agent"]) == led.UA_MAX
    # a drain is a DELTA: the running total stays, the next drain carries only what is new
    assert led.take_denials() == [] and led.total == 2
    led.record(path="/a", permission=W, principal=anon, user_agent="x" * 200)
    assert [r["n"] for r in led.take_denials()] == [1] and led.total == 3
    # a failed write hands its rows back: they rejoin the next drain, merged with what is new
    led.record(path="/a", permission=W, principal=anon, user_agent="x" * 200)
    failed = led.take_denials()
    assert [r["n"] for r in failed] == [1]
    led.restore(failed)
    led.record(path="/a", permission=W, principal=anon, user_agent="x" * 200)
    assert [r["n"] for r in led.take_denials()] == [2] and led.take_denials() == []
    led.clear()
    led.restore(failed)  # a key this process no longer holds comes back whole
    assert led.take_denials() == failed
    led.PATHS_MAX = 1
    for p in ("/w1", "/w2", "/admin/run/z"):
        led.note_machine_write(p)
    assert led.machine_writes == ("/admin/run/z", "/w1")
    assert led.take_machine_writes() == ["/admin/run/z", "/w1"] and not led.machine_writes
    led.observe(attributable=True)
    led.observe()
    assert led.take_checks() == (2, 1) and led.take_checks() == (0, 0)
    assert not led.watched_enough() and led.observed_seconds >= 0


def test_anon_watch_counts_anonymous_only_and_logs_samples(caplog) -> None:
    c = _app(AuthMode.OFF)
    with caplog.at_level(logging.INFO):
        for _ in range(anon_watch.LOG_EVERY):
            c.get("/journal")
    c.get("/journal", headers={"x-api-key": "k"})
    assert anon_watch.ANON_READS["journal"] == anon_watch.LOG_EVERY
    assert caplog.text.count("ANONYMOUS-READ journal") == 2


def test_note_counts_a_missing_principal() -> None:
    app = FastAPI()

    @app.get("/x")
    async def x(request: Request) -> dict[str, str]:
        anon_watch.note("mcp", request, None)
        return {}

    TestClient(app).get("/x")
    assert anon_watch.ANON_READS["mcp"] == 1


def test_present_masks_identities_for_anonymous_and_keeps_shape() -> None:
    posture = {"bootstrap_owners": ["o@example.test"], "would_deny_top": [
        {"path": "/x", "principal_id": "p", "client_ip": "", "user_agent": "u", "what": "w", "n": 2}]}  # fmt: skip
    anon_watch.ANON_READS["b"] += 1
    anon_watch.ANON_READS["a"] += 1
    out = anon_watch.present(posture, Principal.anonymous(frozenset()))
    assert out["redacted"] and out["bootstrap_owners"] == [anon_watch.REDACTED]
    assert out["would_deny_top"] == [{"path": "/x", "principal_id": "<redacted>", "client_ip": "",
                                      "user_agent": "<redacted>", "what": "<redacted>", "n": 2}]  # fmt: skip
    assert list(out["anonymous_reads"]) == ["a", "b"]
    authed = anon_watch.present(posture, Principal.machine("m", auth_method="api_key"))
    assert not authed["redacted"] and authed["bootstrap_owners"] == ["o@example.test"]
    assert anon_watch.present({}, Principal.anonymous(frozenset()))["would_deny_top"] == []


def test_install_sets_the_posture_on_app_state() -> None:
    app = FastAPI()
    anon = Principal.anonymous(frozenset())
    install(app, chain=(), anonymous=anon, mode=AuthMode.REPORT, target=TargetPolicy(frozenset()))
    assert app.state.auth_mode is AuthMode.REPORT and app.state.anonymous_principal is anon
    assert policy.LEDGER is LEDGER and PrincipalKind.ANONYMOUS is anon.kind
