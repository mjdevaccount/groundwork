"""Render the catalog into each client's configuration.

* `render` -- one server's launch for one client, placeholders expanded, env and header NAMES only.
* `render_client` -- every server a client launches, with the env names a caller holds values for.
* `render_desktop` -- a Claude Desktop config whose `mcpServers` is replaced by the catalog's.
* `gateway_rules` -- an agentgateway route's `mcpAuthorization` rules for a `scope: gateway` server.
* `strays` -- the user-wide servers a Claude Code config carries that the catalog scopes elsewhere.

Every function refuses (`Refused`) what the catalog does not describe, so a caller cannot write a
config the catalog does not account for. Values (env, headers) are never part of a render's output
except where the caller supplies them to `render_desktop`, and then never in a message.
"""

from __future__ import annotations

import json
from typing import Any

from mcp_catalog.catalog import GATEWAY, Index, Json, clients_of, tools_of
from mcp_catalog.errors import Refused
from mcp_catalog.layout import Vars, expand

#: Tool tiers a client is never given.
OFF_TIERS = ("parked", "retired")


def render(spec: Json, vars_: Vars) -> Json:
    """One launch: type, command and args (stdio) or url and header names (http), env names."""
    out: Json = {"type": spec["type"]}
    if spec["type"] == "stdio":
        out["command"] = expand(spec["command"], vars_)
        out["args"] = [expand(a, vars_) for a in spec.get("args") or []]
    else:
        out["url"] = expand(spec["url"], vars_)
        out["headers"] = list(spec.get("headers") or [])
    out["env"] = list(spec.get("env") or [])
    out["env_optional"] = list(spec.get("env_optional") or [])
    return out


def render_client(
    idx: Index, client: str, vars_: Vars, server: str | None = None, have: set[str] | None = None
) -> Json:
    """{server: launch} for every server with a `client` launch (or just `server`).

    With `have` (the env names the caller holds values for), each launch's `env` becomes the required
    names plus the optional ones held, and a required name not held, or a held name the catalog does
    not declare, refuses the whole render.
    """
    out: Json = {}
    for name, srv in idx.servers.items():
        spec = clients_of(srv).get(client)
        if spec is None or (server and name != server):
            continue
        r = render(spec, vars_.copy())
        if have is not None:
            missing = sorted(set(r["env"]) - have)
            undeclared = sorted(have - set(r["env"]) - set(r["env_optional"]))
            if missing or undeclared:
                why = ([f"catalog requires env {missing} but no value was supplied"] if missing else []) + (
                    [f"env {undeclared} is not declared in the catalog"] if undeclared else []
                )
                raise Refused(f"{name} ({client}): " + "; ".join(why))
            r["env"] = r["env"] + [e for e in r["env_optional"] if e in have]
            del r["env_optional"]
        out[name] = r
    if server and server not in out:
        raise Refused(f"no catalog server '{server}' with a {client} launch")
    return out


def render_desktop(idx: Index, old: Json, values: dict[str, dict[str, str]], vars_: Vars) -> tuple[Json, list[str]]:
    """(new config, removed server names): `old` with `mcpServers` REPLACED by the catalog's.

    The servers are those scoped `user` with a `claude_desktop` launch. Each one's env values come
    from `values[server]` when supplied, else are carried from its entry in `old`. A required name
    with no value, a value for a name the catalog does not declare, or values for a server Claude
    Desktop does not get refuses the whole write. Every other top-level key of `old` is kept.
    """
    want = {n: s for n, s in idx.servers.items() if s.get("scope") == "user" and "claude_desktop" in clients_of(s)}
    unknown = sorted(set(values) - set(want))
    if unknown:
        raise Refused(f"values supplied for {unknown}, which the catalog does not render into Claude Desktop")
    old_srv: Json = old.get("mcpServers") or {}
    servers: Json = {}
    for name, srv in sorted(want.items()):
        r = render(srv["clients"]["claude_desktop"], vars_.copy())
        if r["type"] != "stdio":
            raise Refused(f"{name}: the Claude Desktop config takes stdio servers only (catalog renders {r['type']})")
        have: dict[str, Any] = (
            dict(values[name]) if name in values else dict((old_srv.get(name) or {}).get("env") or {})
        )
        how = "supplied" if name in values else "carried from the old config"
        missing = [e for e in r["env"] if not have.get(e)]
        undeclared = sorted(set(have) - set(r["env"]) - set(r["env_optional"]))
        if missing or undeclared:
            why = ([f"catalog requires env {missing} but no value is held"] if missing else []) + (
                [f"env {undeclared} is not declared in the catalog"] if undeclared else []
            )
            raise Refused(f"{name} (env {how}): " + "; ".join(why))
        env = {e: str(have[e]) for e in r["env"] + [o for o in r["env_optional"] if o in have]}
        servers[name] = {"command": r["command"], "args": r["args"], **({"env": env} if env else {})}
    return {**old, "mcpServers": servers}, sorted(set(old_srv) - set(servers))


def strays(idx: Index, code_cfg: Json) -> list[str]:
    """User-wide Claude Code servers the catalog scopes elsewhere (agent, project, connector).

    An uncatalogued server is not a stray: the live check reports it instead.
    """
    configured: Json = code_cfg.get("mcpServers") or {}
    return sorted(n for n in configured if n in idx.servers and idx.servers[n].get("scope") != "user")


def split_gateway_tool(name: str) -> tuple[str, str]:
    """(target, tool) for a federated tool name `<target>_<tool>`: the target ends at the FIRST `_`."""
    target, sep, tool = name.partition("_")
    if not sep or not target or not tool:
        raise Refused(f"gateway tool '{name}' is not <target>_<tool>")
    return target, tool


def gateway_rules(srv: Json) -> list[str]:
    """One `mcpAuthorization` CEL rule per target, allowing exactly the server's live tools.

    agentgateway names a federated tool `<target>_<tool>`; a rule reads
    `mcp.tool.target == "<target>" && mcp.tool.name in ["a", "b"]`. Parked and retired tools are
    left out. A server with no live tool refuses: a route with no rules serves EVERY upstream tool.
    """
    if srv.get("scope") != GATEWAY:
        raise Refused("only a scope: gateway server renders gateway rules")
    by_target: dict[str, list[str]] = {}
    for name, td in sorted(tools_of(srv).items()):
        if (td or {}).get("tier") in OFF_TIERS:
            continue
        target, tool = split_gateway_tool(name)
        by_target.setdefault(target, []).append(tool)
    if not by_target:
        raise Refused("a gateway server with no live tool would render a route that serves everything")
    return [
        f"mcp.tool.target == {json.dumps(t)} && mcp.tool.name in [{', '.join(json.dumps(n) for n in names)}]"
        for t, names in sorted(by_target.items())
    ]
