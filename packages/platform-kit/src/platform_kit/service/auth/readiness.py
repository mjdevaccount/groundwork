"""IS IT SAFE TO FLIP TO ENFORCE? -- one pure function, and the reasons it says no.

It returns BLOCKERS, not just a verdict: `ready: false` with `["window too short: 0s of 21600s"]`
is an instruction; a bare `false` is a thing to argue with. Every rule is FAIL-CLOSED -- absence of
evidence is never evidence of absence -- and each exists because its absence once produced a
confident wrong answer.

The consumer names its own settings and stores in the blocker text through `Terms` (the library
knows no environment variable or table), and says which paths are the SCHEDULED-WRITER PLANE: the
population a flip most endangers, and one a weekend window never sees.
"""

from __future__ import annotations

import dataclasses

from .target import TargetPolicy


@dataclasses.dataclass(frozen=True, slots=True)
class Terms:
    """What the blockers call the consumer's things, and which paths are the scheduled-writer plane.

    `plane_prefixes` are path prefixes; `plane_paths` is how the blocker writes them."""

    target_setting: str = "the target anonymous-permissions setting"
    owner_setting: str = "the bootstrap role map"
    roles_store: str = "the managed role map"
    verifier: str = "identity-token"
    plane: str = "cron"
    plane_paths: str = "/admin/run/*"
    plane_prefixes: tuple[str, ...] = ("/admin/run/",)
    window_hint: str = "check the window covers a day the scheduled writers run, not a weekend or a holiday"


TERMS = Terms()


def denial_key(
    *, path: str, method: str, permission: str, principal_kind: str, principal_id: str, client_ip: str, user_agent: str
) -> str:
    """THE identity of a would-be denial, built in ONE place: the in-memory ledger and a durable
    read answer the same posture field, so their shapes are a contract and this string must not be
    written twice."""
    return (
        f"{method or '?'} {path} | needs={permission} | "
        f"had={principal_kind}:{principal_id} | from={client_ip or '?'} | ua={user_agent or '?'}"
    )


def plane_writes(paths: tuple[str, ...], prefixes: tuple[str, ...] = TERMS.plane_prefixes) -> tuple[str, ...]:
    """The machine-write paths that belong to the scheduled-writer plane. Other credentialed writes
    are real but are not the population the plane blocker protects: a synthetic probe that writes
    every few seconds all weekend would otherwise fill the evidence on exactly the day it is blind."""
    return tuple(p for p in paths if p.startswith(prefixes))


@dataclasses.dataclass(frozen=True, slots=True)
class Readiness:
    ready: bool
    blockers: tuple[str, ...]


def evaluate(
    *,
    already_enforcing: bool,
    credentials: int,
    durable_ok: bool,
    would_deny_total: int,
    observed_seconds: int,
    min_seconds: int,
    observed_checks: int,
    min_checks: int,
    attributed_checks: int,
    machine_write_paths: tuple[str, ...],
    bootstrap_owners: int,
    access_configured: bool,
    access_verified: bool,
    target: TargetPolicy,
    terms: Terms = TERMS,
) -> Readiness:
    """The gate: ready only when NOTHING below objects."""
    blockers: list[str] = []

    # 1. A target nobody declared is a question nobody asked: scored against a mirror of the live
    #    policy, the ledger is guaranteed to find nothing.
    if not target.declared:
        blockers.append(
            f"no target policy declared — set {terms.target_setting} to the "
            "anonymous grant you intend to enforce (or 'none'). Readiness is a claim about a "
            "SPECIFIC posture; scored against the live one it is always vacuously clean."
        )

    # 2. Callers we cannot name are callers we cannot fix: a window with no attributable check gives
    #    an empty breakdown for reasons unrelated to the traffic being safe.
    if observed_checks > 0 and attributed_checks <= 0:
        blockers.append(
            f"caller attribution is blind: {observed_checks} checks observed, 0 attributable. "
            "A would-deny breakdown nobody can act on is not evidence."
        )

    # 3. WHAT the window watched, not just how long: require a SEEN credentialed write on the
    #    scheduled-writer plane. An empty set is an unwatched window, not a clean one.
    if not plane_writes(machine_write_paths, terms.plane_prefixes):
        blockers.append(
            f"the window has not observed a single authenticated {terms.plane}-plane machine WRITE "
            f"({terms.plane_paths}). Under "
            f"{target.label} every {terms.plane_paths} caller needs a credential, and a soak that never "
            f"saw the {terms.plane} plane run is not evidence about it — {terms.window_hint}."
        )

    # 4. The evidence itself.
    if would_deny_total > 0:
        blockers.append(
            f"{would_deny_total} request(s) would be denied under {target.label} — see would_deny_top for who and where"
        )
    if not durable_ok:
        blockers.append(
            "the durable ledger is unreadable — a count we could not fetch is not a "
            "clean count (process-local numbers are being reported instead)"
        )
    if observed_seconds < min_seconds:
        blockers.append(f"window too short: {observed_seconds}s of {min_seconds}s")
    if observed_checks < min_checks:
        blockers.append(f"too few checks observed: {observed_checks} of {min_checks}")

    # 5. Lockout guards: enforcing without a way back in.
    if credentials <= 0:
        blockers.append("no credentials are configured; enforcing would deny everyone")
    if bootstrap_owners <= 0:
        blockers.append(
            f"no owner in {terms.owner_setting} — no break-glass identity survives a DB "
            f"outage, and the path that would repopulate {terms.roles_store} is ADMIN-gated"
        )
    if access_configured and not access_verified:
        blockers.append(
            f"the {terms.verifier} verifier is configured but NOT verifying — every human would "
            "fall to anonymous, including whoever would flip this back"
        )

    if already_enforcing:
        blockers.append("already enforcing")

    return Readiness(ready=not blockers, blockers=tuple(blockers))
