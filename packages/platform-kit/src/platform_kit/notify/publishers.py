"""The declared sender registry: WHO may spend a shared push quota.

A separate file from the policy on purpose: the policy's bytes are sha256-pinned by every
consumer's cases file, and a new sender must not move that pin. Stdlib only, like `policy`.

The registry is the CONSUMER's data: a sender inventory belongs to whoever runs the senders, so
this module ships the schema and the checks, and reads the file from `load(path)`, else
`$PLATFORM_KIT_NOTIFY_PUBLISHERS`. Neither is a ValueError (the CLI's exit 2), never a default.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from .policy import _PUBLISHER

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .policy import NtfyPolicy

#: The environment variable naming the registry file when no path is passed.
REGISTRY_ENV: Final = "PLATFORM_KIT_NOTIFY_PUBLISHERS"
#: How a sender reaches the push server: a policy-reading library, its own post, an Alertmanager
#: webhook, an uptime monitor's alert provider, a CI job step.
ROUTES: Final = frozenset({"library", "direct", "am-webhook", "gatus", "ci"})
#: gated = decides by the policy before every push and writes the ledger; counted = lands in the
#: ledger after the fact (`counted_by` says how); exempt = needs neither, with the reason;
#: uncounted = a KNOWN hole, allowed only with `owed` (what closes it).
MODES: Final = frozenset({"gated", "counted", "exempt", "uncounted"})
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


@dataclass(frozen=True)
class Sender:
    """One declared sender: where it lives, how it posts, and the ledger publisher names it owns."""

    name: str
    repo: str
    where: tuple[str, ...]
    route: str
    mode: str
    publishers: frozenset[str]
    why: str
    owed: str = ""
    counted_by: str = ""


def _text(entry: Mapping[str, Any], key: str, who: str) -> str:
    v = entry.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"sender {who}: `{key}` is missing or empty")
    return v


def _sender(e: Mapping[str, Any], seen_names: set[str], seen_pubs: set[str]) -> Sender:
    name = e.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError(f"sender name {name!r} is not [a-z0-9-]")
    if name in seen_names:
        raise ValueError(f"sender {name}: declared twice")
    seen_names.add(name)
    route, mode = e.get("route"), e.get("mode")
    if route not in ROUTES:
        raise ValueError(f"sender {name}: route {route!r} not in {sorted(ROUTES)}")
    if mode not in MODES:
        raise ValueError(f"sender {name}: mode {mode!r} not in {sorted(MODES)}")
    where = e.get("where")
    if not isinstance(where, list) or not where or not all(isinstance(w, str) and w for w in where):
        raise ValueError(f"sender {name}: `where` must be a non-empty list of paths")
    pubs = e.get("publishers", [])
    if not isinstance(pubs, list) or not all(isinstance(p, str) and _PUBLISHER.fullmatch(p) for p in pubs):
        raise ValueError(f"sender {name}: `publishers` must be a list of safe ledger names")
    dup = seen_pubs & set(pubs)
    if dup:
        raise ValueError(f"sender {name}: publisher(s) {sorted(dup)} already declared by another sender")
    seen_pubs |= set(pubs)
    owed = e.get("owed", "")
    if mode == "uncounted":
        owed = _text(e, "owed", name)  # a known hole is allowed only with what closes it
    elif owed:
        raise ValueError(f"sender {name}: `owed` on a {mode} sender -- the gap is closed, drop it")
    return Sender(
        name=name,
        repo=_text(e, "repo", name),
        where=tuple(where),
        route=route,
        mode=mode,
        publishers=frozenset(pubs),
        why=_text(e, "why", name),
        owed=owed,
        counted_by=_text(e, "counted_by", name) if mode == "counted" else "",
    )


def parse(raw: Mapping[str, Any]) -> tuple[Sender, ...]:
    """The registry, validated. Raises ValueError naming the first thing wrong."""
    if raw.get("schema") != 1:
        raise ValueError(f"schema {raw.get('schema')!r}, this reader knows 1")
    seen_names: set[str] = set()
    seen_pubs: set[str] = set()
    return tuple(_sender(e, seen_names, seen_pubs) for e in raw["senders"])


def registry_path(path: Path | str | None = None) -> Path:
    """The registry file: PATH, else `$PLATFORM_KIT_NOTIFY_PUBLISHERS`. Neither = ValueError naming both."""
    p = path or os.environ.get(REGISTRY_ENV)
    if not p:
        raise ValueError(f"no sender registry configured: pass --registry / load(path) or set {REGISTRY_ENV}")
    return Path(p)


def load(path: Path | str | None = None) -> tuple[Sender, ...]:
    """Read and validate the registry file (`registry_path()` resolves which one)."""
    return parse(json.loads(registry_path(path).read_text(encoding="utf-8")))


def policy_findings(senders: tuple[Sender, ...], policy: NtfyPolicy) -> list[str]:
    """An exemption in the policy names a publisher; that publisher must be a declared sender's."""
    declared: set[str] = set().union(*(s.publishers for s in senders))
    return [
        f"policy exempts publisher {p!r} from {what}, but no sender in the registry declares it"
        for what, names in (("the cap", policy.cap_exempt), ("the reserve", policy.reserve_exempt))
        for p in sorted(names - declared)
    ]


def uncounted(senders: tuple[Sender, ...]) -> list[Sender]:
    """The senders that are a declared hole: they spend the quota and nothing counts it."""
    return [s for s in senders if s.mode == "uncounted"]
