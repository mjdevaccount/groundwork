"""Who is calling and what they may do (extra `[service]`; the token verifier is `[auth]`).

The split that keeps it open to a new credential without editing a security-critical file:

  AUTHENTICATION  `authenticators`  "who is this?"      -> a `Principal`, one class per credential
  AUTHORIZATION   `policy`          "may they do this?" -> a route-declared dependency
  ROLLOUT         `policy.AuthMode` + `target` + `readiness`: `report` records what the TARGET
                  posture would refuse while changing nothing, and `readiness.evaluate` says
                  whether it is safe to flip to `enforce` -- and if not, WHY NOT.

Modules:
  principal       Permission / Role / Principal (pure values)
  authenticators  the Authenticator and TokenVerifier protocols, the API-key and JWT credentials,
                  the in-process key-usage view, `authenticate()` (the chain)
  roles           email -> Role (a managed map over an immutable bootstrap), the two parsers
  target          the posture readiness is judged against (declared, never inferred)
  readiness       the pure enforce gate, returning blockers
  policy          the FastAPI dependencies (`requires`, `requires_identity`), the would-deny ledger
  anon_watch      what an anonymous caller sees, and which surfaces it still reads
  jwks            `[auth]`: a JWKS-backed JWT verifier, with an identity-proxy vendor as an adapter
  guard           the shared-secret guard on mutating requests (re-exported here)

Composition (which credentials exist, where the role map and the durable ledgers live, the
posture endpoint) is the consumer's: every module here takes what it needs as an argument.
"""

from __future__ import annotations

from .guard import DETAIL, MUTATING, ApiKeyGuard, install_api_key_guard

__all__ = ["DETAIL", "MUTATING", "ApiKeyGuard", "install_api_key_guard"]
