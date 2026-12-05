"""PURE. Who a verified assertion is, and the endpoint's fail-closed configuration.

CALLER IS THE AUTHENTICATED IDENTITY, never a tool argument. The verified assertion's client id
(a service token) or email (a person signed in through the proxy) maps through `clients`
(`key=label,...`) to `mcp:<label>`; an unmapped but valid service token becomes
`mcp:<client_id[:8]>`, an unmapped person `mcp:<email local part>`. The middleware takes `caller`
as free text, so a model-supplied value would make its ledger spoofable.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

#: the middleware's caller column is 32 chars
CALLER_MAX = 32


class ConfigError(ValueError):
    """The origin check cannot run: the endpoint must not start."""


@dataclass(frozen=True)
class McpConfig:
    """The endpoint's settings: the proxy team and audiences, the public host, the caller map."""

    team_domain: str
    audiences: tuple[str, ...]
    public_host: str
    clients: dict[str, str] = field(default_factory=dict[str, str])
    port: int = 9301
    extra_hosts: tuple[str, ...] = ()


def _csv(raw: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def normalise_team(raw: str) -> str:
    """`x.cloudflareaccess.com/` -> `https://x.cloudflareaccess.com` (the issuer form)."""
    team = raw.strip().rstrip("/")
    return team if not team or team.startswith("https://") else "https://" + team


def build_config(
    *,
    upstream: str,
    bearer: str,
    team_domain: str,
    audiences: str,
    public_host: str,
    clients: str = "",
    port: int = 9301,
    extra_hosts: str = "",
) -> McpConfig:
    """The endpoint's config, or ConfigError naming every missing value. FAIL CLOSED: without the
    team domain and an audience the origin check cannot run, and this process must never answer
    /mcp unauthenticated; without the upstream or its bearer it can answer nothing."""
    required = (
        ("RESEARCH_URL", upstream),
        ("RESEARCH_AUTH_TOKEN", bearer),
        ("CF_ACCESS_TEAM_DOMAIN", team_domain),
        ("RESEARCH_MCP_CF_AUD", audiences),
        ("RESEARCH_MCP_PUBLIC_HOST", public_host),
    )
    missing = [name for name, v in required if not v.strip()]
    if missing:
        raise ConfigError(f"research-mcp: refusing to start, unset: {', '.join(missing)}")
    auds = _csv(audiences)
    if not auds:
        raise ConfigError("research-mcp: refusing to start, RESEARCH_MCP_CF_AUD names no audience")
    return McpConfig(
        team_domain=normalise_team(team_domain),
        audiences=auds,
        public_host=public_host.strip(),
        clients=parse_clients(clients),
        port=port,
        extra_hosts=_csv(extra_hosts),
    )


def parse_clients(raw: str) -> dict[str, str]:
    """`key=label,...`. A key is a service token's client id (`<id>.access`) or, for the identity
    path, a person's email -- lowercased, because the identity provider decides the claim's case."""
    out: dict[str, str] = {}
    for part in raw.split(","):
        if "=" in part:
            cid, label = part.split("=", 1)
            cid = cid.strip()
            if cid and label.strip():
                out[cid.lower() if "@" in cid else cid] = label.strip()
    return out


def caller_for(claims: Mapping[str, object], clients: Mapping[str, str]) -> str:
    """The ledger caller for a verified assertion, capped at CALLER_MAX.

    A SERVICE TOKEN's assertion carries `common_name` = its client id; an IDENTITY assertion has no
    `common_name` but an `email` -- a person is never ledgered as an opaque id. Who may pass is the
    proxy's policy alone; this only names them."""
    cid = str(claims.get("common_name") or "")
    email = str(claims.get("email") or "").strip().lower()
    if cid:
        label = clients.get(cid) or cid[:8]
    elif email:
        label = clients.get(email) or email.split("@", 1)[0]
    else:
        label = str(claims.get("sub") or "")[:8] or "unknown"
    return ("mcp:" + label)[:CALLER_MAX]


def query_hash(q: str) -> str:
    """The log line's stand-in for the query text, which is never logged (the ledger's privacy
    rule). Continuity-frozen: sha256[:16], the stamp earlier log lines carry."""
    return hashlib.sha256(q.encode("utf-8")).hexdigest()[:16]


def allowed_hosts(cfg: McpConfig) -> list[str]:
    """The Host allow-list: the public name, loopback, and the consumer's extras (its container
    name on the internal network, any LAN name)."""
    return [
        cfg.public_host,
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
        *cfg.extra_hosts,
    ]
