"""A `scope: gateway` server equals the profile its agentgateway route serves.

Which tools a gateway route serves is decided by its `mcpAuthorization` CEL rules; which tools it
SHOULD serve is the catalog's gateway server. Two lists of one thing drift unless something
compares them, so this does, both directions:

* `gateway-extra` -- the gateway allows a tool the catalog does not list (an unreviewed exposure)
* `gateway-missing` -- the catalog lists a tool the gateway does not allow (a promise nothing keeps)
* `gateway-config` -- the config file, or the named route, is not where the catalog points

The rules it reads are the shape `render.gateway_rules` writes:
`mcp.tool.target == "<t>" && mcp.tool.name in ["a", ...]`, one per target. Any other rule shape is
`Blind`, never skipped: a rule this cannot parse could allow anything. No CEL evaluator is pulled
in on purpose -- the check refuses rules outside the one shape rather than half-evaluating CEL.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable

import yaml

from mcp_catalog.catalog import GATEWAY, Json, tools_of
from mcp_catalog.errors import Blind, Finding
from mcp_catalog.render import OFF_TIERS

#: (repo, path) -> the file's text, or None when the path does not exist there.
Reader = Callable[[str, str], str | None]

RULE = re.compile(
    r'^\s*mcp\.tool\.target\s*==\s*"([A-Za-z0-9_-]+)"\s*&&\s*mcp\.tool\.name\s+in\s+\[([^\]]*)\]\s*$', re.S
)
NAME = re.compile(r'^\s*"([A-Za-z0-9_.-]+)"\s*$')


class ConfigMissing(Exception):
    """The route the catalog names is not in the config, or has no rules: a finding, not blindness."""


def git_reader(repos_root: str, ref: str = "origin/main", fetch: bool = True) -> Reader:
    """A reader of `<repos_root>/<repo>` at `ref` (fetched first): what is merged, never a working tree."""
    remote, _, branch = ref.partition("/")

    def read(repo: str, path: str) -> str | None:
        where = f"{repos_root}/{repo}"
        try:
            if fetch and branch:
                subprocess.run(
                    ["git", "-C", where, "fetch", "-q", remote, branch],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=True,
                )
            got = subprocess.run(
                ["git", "-C", where, "show", f"{ref}:{path}"],
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Blind(f"cannot read {repo} {ref} ({where}): {exc}") from exc
        if got.returncode == 0:
            return got.stdout
        if "does not exist" in got.stderr or "exists on disk, but not in" in got.stderr:
            return None
        raise Blind(f"git show {repo} {ref}:{path} failed: {got.stderr.strip()[:200]}")

    return read


def _routes(cfg: object, route: str) -> list[Json]:
    if not isinstance(cfg, dict):
        return []
    return [
        r
        for b in cfg.get("binds") or []
        for lst in (b or {}).get("listeners") or []
        for r in (lst or {}).get("routes") or []
        if isinstance(r, dict) and r.get("name") == route
    ]


def served_tools(config_text: str, route: str, where: str) -> set[str]:
    """`<target>_<tool>` for every tool the named route's `mcpAuthorization` rules allow."""
    try:
        cfg = yaml.safe_load(config_text)
    except yaml.YAMLError as exc:
        raise Blind(f"{where} does not parse: {exc}") from exc
    routes = _routes(cfg, route)
    if len(routes) != 1:
        raise ConfigMissing(f"{where}: {len(routes)} routes named '{route}' (want exactly 1)")
    rules = ((routes[0].get("policies") or {}).get("mcpAuthorization") or {}).get("rules")
    if not rules:
        raise ConfigMissing(f"{where}: route '{route}' has no mcpAuthorization rules (every tool would be served)")
    out: set[str] = set()
    for rule in rules:
        m = RULE.match(str(rule))
        if not m:
            raise Blind(f"{where}: route '{route}' rule is not `target == \"t\" && name in [...]`: {str(rule)[:120]!r}")
        target = m.group(1)
        for n in (n for n in m.group(2).split(",") if n.strip()):
            nm = NAME.match(n)
            if not nm:
                raise Blind(f"{where}: route '{route}' target {target}: unreadable name {n.strip()!r}")
            out.add(f"{target}_{nm.group(1)}")
    return out


def gateway_findings(servers: Json, read: Reader) -> list[Finding]:
    """Findings for every `scope: gateway` server; `Blind` when a profile cannot be read."""
    out: list[Finding] = []
    for name, srv in servers.items():
        if srv.get("scope") != GATEWAY:
            continue
        gw = srv["gateway"]
        where = f"{gw['repo']}:{gw['config']}"
        text = read(gw["repo"], gw["config"])
        if text is None:
            out.append(Finding(f"gateway-config {name}", f"GATEWAY {name}: {where} does not exist"))
            continue
        try:
            served = served_tools(text, gw["route"], where)
        except ConfigMissing as exc:
            out.append(Finding(f"gateway-config {name}", f"GATEWAY {name}: {exc}"))
            continue
        listed = {t for t, td in tools_of(srv).items() if (td or {}).get("tier") not in OFF_TIERS}
        for t in sorted(served - listed):
            out.append(
                Finding(
                    f"gateway-extra {name}/{t}",
                    f"GATEWAY {name}: {where} route '{gw['route']}' serves {t}, which the catalog does not list",
                )
            )
        for t in sorted(listed - served):
            out.append(
                Finding(
                    f"gateway-missing {name}/{t}",
                    f"GATEWAY {name}: the catalog lists {t}, but {where} route '{gw['route']}' does not serve it",
                )
            )
    return out
