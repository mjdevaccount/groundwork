"""THE POLICY THE OPERATOR IS ABOUT TO SET -- evaluated against live traffic before it is set.

Readiness to enforce is a question about a policy that is not live yet, so it is answered against
that policy, the TARGET, never the one in force. A ledger that recorded a would-be denial only
when the LIVE policy refused the caller could not see the callers the gate exists to protect: an
anonymous scheduler writing while anonymous still held WRITE sailed through the allow branch,
uncounted, and the gate reported zero would-be denials over a day of traffic -- arithmetically
correct and worthless, and the flip it cleared refused every scheduled write.

The target is DECLARED, never inferred. An undeclared target MIRRORS the live grant (which keeps
the ledger meaningful) but `readiness.evaluate` refuses to call it ready: scored against the live
policy, readiness is always vacuously clean.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json

from .principal import Permission, Principal, PrincipalKind
from .roles import parse_permissions

#: the explicit word for "anonymous gets nothing" -- an empty value cannot say it (see `target_from`)
NONE_WORD = "none"


@dataclasses.dataclass(frozen=True, slots=True)
class TargetPolicy:
    """The posture readiness is judged against: `enforce`, plus an anonymous grant. `declared` says
    whether the operator stated it or it mirrors the live grant."""

    anonymous_permissions: frozenset[Permission]
    declared: bool = False

    def permissions_for(self, principal: Principal) -> frozenset[Permission]:
        """What this principal would hold POST-FLIP: only the anonymous grant is policy-configured;
        a human's or machine's permissions come from its role and do not change."""
        if principal.kind is PrincipalKind.ANONYMOUS:
            return self.anonymous_permissions
        return principal.permissions

    def would_deny(self, principal: Principal, permission: Permission) -> bool:
        """Would `enforce` with this anonymous grant reject this exact request? Independent of the
        LIVE mode and grant -- that independence is the whole point."""
        return permission not in self.permissions_for(principal)

    @property
    def label(self) -> str:
        """Log/JSON-safe rendering: permission names only."""
        perms = ",".join(sorted(p.value for p in self.anonymous_permissions)) or "(none)"
        return f"enforce|anon={perms}" if self.declared else f"undeclared(mirroring live: {perms})"

    def fingerprint(self) -> str:
        """A stable 12-hex hash of the target. Fold it into the observation window's identity, so
        CHANGING THE TARGET RESETS THE WINDOW: evidence gathered against one anonymous grant says
        nothing about another."""
        payload = {"declared": self.declared, "anon": sorted(p.value for p in self.anonymous_permissions)}
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]


def target_from(raw: str, *, live_anonymous: frozenset[Permission]) -> TargetPolicy:
    """The target from a configured string. Empty is ambiguous ("anonymous gets nothing" and "never
    set" look the same), so it is UNDECLARED and mirrors `live_anonymous`; an operator who means
    zero permissions says `none` (any case), which a missing value cannot produce."""
    text = (raw or "").strip()
    if not text:
        return TargetPolicy(anonymous_permissions=live_anonymous, declared=False)
    if text.lower() == NONE_WORD:
        return TargetPolicy(anonymous_permissions=frozenset(), declared=True)
    return TargetPolicy(anonymous_permissions=parse_permissions(text), declared=True)
