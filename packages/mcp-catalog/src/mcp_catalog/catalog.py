"""The catalog: load it, validate it against the packaged schema, and resolve tool names onto it.

A session sees an MCP tool as `mcp__<prefix>__<tool>`, where the prefix is the server's name (or,
for a claude.ai connector, its connector id). `Index` maps such a name back onto the catalog, and
`ref_problem` says why a name a charter, hook or matcher writes does not resolve.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from typing import TYPE_CHECKING, Any

import jsonschema
import yaml

from mcp_catalog.errors import Blind, Finding

if TYPE_CHECKING:
    import pathlib

#: A catalog (or one server, one tool, one launch) as parsed: plain JSON-shaped data.
Json = dict[str, Any]

#: `mcp__<server>__<tool>`; the server segment never holds `__`, so the lazy match stops at the first.
MCP_REF = re.compile(r"mcp__([A-Za-z0-9_-]+?)__([A-Za-z0-9_-]+|\.\*|\*)")

#: The scope of a server that loads inline in agent charters.
AGENT = "agent"
#: The scope of a server whose profile an MCP gateway serves.
GATEWAY = "gateway"
#: The clients a server's `clients:` may name.
CLIENTS = ("claude_code", "claude_desktop")


def load_catalog(path: pathlib.Path) -> Json:
    """The catalog file as a mapping. Unreadable, unparseable or not a mapping is `Blind`."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise Blind(f"cannot read {path.name}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise Blind(f"{path.name} does not parse: {exc}") from exc
    if not isinstance(data, dict):
        raise Blind(f"{path.name} is not a mapping")
    return data


def schema() -> Json:
    """The packaged catalog JSON schema (Draft 2020-12)."""
    text = resources.files("mcp_catalog").joinpath("catalog.schema.json").read_text(encoding="utf-8")
    loaded: Json = json.loads(text)
    return loaded


def schema_findings(cat: Json) -> list[Finding]:
    """One finding per schema violation, keyed by where it is (`schema servers/x/tools/y`)."""
    out: list[Finding] = []
    errors = jsonschema.Draft202012Validator(schema()).iter_errors(cat)
    for err in sorted(errors, key=lambda e: [str(p) for p in e.absolute_path]):
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(Finding(f"schema {where}", f"SCHEMA {where}: {err.message}"))
    return out


def tools_of(srv: Json) -> Json:
    """A server's `tools:` mapping ({} when absent)."""
    tools: Json = srv.get("tools") or {}
    return tools


def clients_of(srv: Json) -> Json:
    """A server's `clients:` mapping ({} when absent)."""
    clients: Json = srv.get("clients") or {}
    return clients


class Index:
    """Maps a session-visible `mcp__<prefix>__<tool>` name onto the catalog."""

    def __init__(self, cat: Json) -> None:
        self.servers: Json = cat.get("servers") or {}
        self.prefix: dict[str, str] = {}
        self.renamed: dict[tuple[str, str], str] = {}
        for name, srv in self.servers.items():
            self.prefix[srv.get("connector_id") or name] = name
            for tool, td in tools_of(srv).items():
                for old in (td or {}).get("renamed_from") or []:
                    self.renamed[(name, old)] = tool

    def resolve(self, prefix: str, tool: str) -> tuple[str, str | None, Json | None]:
        """(kind, server, tool definition); kind is ok, wildcard, unknown-server, unknown-tool or renamed."""
        server = self.prefix.get(prefix)
        if server is None:
            return "unknown-server", None, None
        if tool in (".*", "*"):
            return "wildcard", server, None
        td: Json | None = tools_of(self.servers[server]).get(tool)
        if td is not None:
            return "ok", server, td
        if (server, tool) in self.renamed:
            return "renamed", server, None
        return "unknown-tool", server, None

    def ref(self, server: str, tool: str) -> str:
        """The name a session sees for one catalog tool."""
        return f"mcp__{self.servers[server].get('connector_id') or server}__{tool}"


def ref_problem(idx: Index, prefix: str, tool: str) -> str | None:
    """Why `mcp__<prefix>__<tool>` does not name a live catalog tool, or None when it does."""
    kind, server, td = idx.resolve(prefix, tool)
    if kind == "unknown-server":
        return f"server '{prefix}' is not in the catalog"
    if kind == "unknown-tool":
        return f"tool '{tool}' is not in catalog server '{server}'"
    if kind == "renamed":
        return f"'{tool}' was renamed to '{idx.renamed[(str(server), tool)]}' (catalog renamed_from)"
    if td is not None and td.get("tier") == "retired":
        return f"'{tool}' is retired in the catalog"
    return None


def ref_findings(idx: Index, text: str, key: str, label: str) -> list[Finding]:
    """A finding for every literal `mcp__` name in `text` that does not resolve, line by line.

    `key` and `label` prefix the finding key and message (`hook-unknown hooks/x.py`, `HOOK hooks/x.py`).
    """
    out: list[Finding] = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in MCP_REF.finditer(line):
            prob = ref_problem(idx, m.group(1), m.group(2))
            if prob:
                out.append(Finding(f"{key} {m.group(0)}", f"{label}:{n} names {m.group(0)}: {prob}"))
    return out
