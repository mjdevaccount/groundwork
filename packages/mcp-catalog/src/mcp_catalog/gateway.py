"""A `scope: gateway` server equals the profile its agentgateway route serves.

Which tools a gateway route serves is decided by its `mcpAuthorization` CEL rules; which tools it
SHOULD serve is the catalog's gateway server. Two lists of one thing drift unless something
compares them, so this does, both directions:

* `gateway-extra` -- the gateway allows a tool the catalog does not list (an unreviewed exposure)
* `gateway-missing` -- the catalog lists a tool the gateway does not allow (a promise nothing keeps)
* `gateway-config` -- the config file, or the named route, is not where the catalog points, or a
  rule's target holds `_` (its tools' federated names cannot be split back into target and tool)

Tools are compared as (target, tool) pairs, the catalog's names split at their first `_` exactly as
`render.gateway_rules` splits them, so the check and the render cannot disagree. Messages name what
was read as `<repo> <ref>:<path>` when the reader carries a `ref` (`GitReader` does).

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
from mcp_catalog.errors import Blind, Finding, Refused
from mcp_catalog.render import OFF_TIERS, split_gateway_tool

#: (repo, path) -> the file's text, or None when the path does not exist there.
Reader = Callable[[str, str], str | None]

RULE = re.compile(
    r'^\s*mcp\.tool\.target\s*==\s*"([A-Za-z0-9_-]+)"\s*&&\s*mcp\.tool\.name\s+in\s+\[([^\]]*)\]\s*$', re.S
)
NAME = re.compile(r'^\s*"([A-Za-z0-9_.-]+)"\s*$')


class ConfigMissing(Exception):
    """The route the catalog names is not in the config, or has no rules: a finding, not blindness."""


class GitReader:
    """A reader of `<repos_root>/<repo>` at `ref` (fetched first): what is merged, never a working tree.

    `ref` is part of every message a check writes about what it read (`<repo> <ref>:<path>`).
    """

    def __init__(self, repos_root: str, ref: str = "origin/main", fetch: bool = True) -> None:
        """Read under `repos_root` at `ref`; `fetch` first fetches the ref's branch from its remote."""
        self.repos_root: str = repos_root
        self.ref: str = ref
        self.fetch: bool = fetch

    def __call__(self, repo: str, path: str) -> str | None:
        """The file's text at the ref, or None when the path does not exist there."""
        where = f"{self.repos_root}/{repo}"
        remote, _, branch = self.ref.partition("/")
        try:
            if self.fetch and branch:
                subprocess.run(
                    ["git", "-C", where, "fetch", "-q", remote, branch],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=True,
                )
            got = subprocess.run(
                ["git", "-C", where, "show", f"{self.ref}:{path}"],
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Blind(f"cannot read {repo} {self.ref} ({where}): {exc}") from exc
        if got.returncode == 0:
            return got.stdout
        if "does not exist" in got.stderr or "exists on disk, but not in" in got.stderr:
            return None
        raise Blind(f"git show {repo} {self.ref}:{path} failed: {got.stderr.strip()[:200]}")


def git_reader(repos_root: str, ref: str = "origin/main", fetch: bool = True) -> GitReader:
    """The default reader: `GitReader(repos_root, ref, fetch)`."""
    return GitReader(repos_root, ref, fetch)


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


def served_pairs(config_text: str, route: str, where: str) -> set[tuple[str, str]]:
    """(target, tool) for every tool the named route's `mcpAuthorization` rules allow.

    A rule whose target holds `_` is `ConfigMissing`: agentgateway names the tool `<target>_<tool>`,
    and a name split at its first `_` (as the catalog's are) cannot give that target back.
    """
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
    out: set[tuple[str, str]] = set()
    for rule in rules:
        m = RULE.match(str(rule))
        if not m:
            raise Blind(f"{where}: route '{route}' rule is not `target == \"t\" && name in [...]`: {str(rule)[:120]!r}")
        target = m.group(1)
        for n in (n for n in m.group(2).split(",") if n.strip()):
            nm = NAME.match(n)
            if not nm:
                raise Blind(f"{where}: route '{route}' target {target}: unreadable name {n.strip()!r}")
            out.add((target, nm.group(1)))
    split = sorted({t for t, _ in out if "_" in t})
    if split:
        raise ConfigMissing(
            f"{where}: route '{route}' target(s) {split} contain '_': a federated name <target>_<tool> "
            "splits at its first '_', so the catalog cannot name these tools"
        )
    return out


def served_tools(config_text: str, route: str, where: str) -> set[str]:
    """`<target>_<tool>` for every tool the named route's `mcpAuthorization` rules allow."""
    return {f"{t}_{n}" for t, n in served_pairs(config_text, route, where)}


def _listed(srv: Json) -> tuple[set[tuple[str, str]], set[str]]:
    pairs: set[tuple[str, str]] = set()
    unsplit: set[str] = set()
    for t, td in tools_of(srv).items():
        if (td or {}).get("tier") in OFF_TIERS:
            continue
        try:
            pairs.add(split_gateway_tool(t))
        except Refused:  # no <target>_<tool> shape: no rule can ever serve it
            unsplit.add(t)
    return pairs, unsplit


def gateway_findings(servers: Json, read: Reader) -> list[Finding]:
    """Findings for every `scope: gateway` server; `Blind` when a profile cannot be read."""
    out: list[Finding] = []
    for name, srv in servers.items():
        if srv.get("scope") != GATEWAY:
            continue
        gw = srv["gateway"]
        ref = getattr(read, "ref", None)
        where = f"{gw['repo']} {ref}:{gw['config']}" if ref else f"{gw['repo']}:{gw['config']}"
        text = read(gw["repo"], gw["config"])
        if text is None:
            out.append(Finding(f"gateway-config {name}", f"GATEWAY {name}: {where} does not exist"))
            continue
        try:
            served = served_pairs(text, gw["route"], where)
        except ConfigMissing as exc:
            out.append(Finding(f"gateway-config {name}", f"GATEWAY {name}: {exc}"))
            continue
        listed, unsplit = _listed(srv)
        for t in sorted(f"{a}_{b}" for a, b in served - listed):
            out.append(
                Finding(
                    f"gateway-extra {name}/{t}",
                    f"GATEWAY {name}: {where} route '{gw['route']}' serves {t}, which the catalog does not list",
                )
            )
        for t in sorted({f"{a}_{b}" for a, b in listed - served} | unsplit):
            out.append(
                Finding(
                    f"gateway-missing {name}/{t}",
                    f"GATEWAY {name}: the catalog lists {t}, but {where} route '{gw['route']}' does not serve it",
                )
            )
    return out
