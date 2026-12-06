"""The repository checks: charters, hook scripts, C# tool sources and the catalog's own conventions.

Each returns a list of `Finding`s; an input that cannot be read is `Blind`.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from mcp_catalog.catalog import AGENT, MCP_REF, Index, Json, clients_of, ref_findings, ref_problem, tools_of
from mcp_catalog.errors import Blind, Finding
from mcp_catalog.layout import expand

if TYPE_CHECKING:
    import pathlib

    from mcp_catalog.agents import Charters
    from mcp_catalog.layout import Layout, Vars

#: An owned tool's name: `<domain>_<verb>_<noun>`, lower snake case, three segments or more.
NEW_NAME = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}$")
#: The C# MCP SDK's tool attribute, optionally with arguments (`Name = "..."`).
TOOL_ATTR = re.compile(r"\[McpServerTool\b(?!Type)(?:\s*\(([^)]*)\))?")
TOOL_METHOD = re.compile(r"public\s+(?:static\s+)?(?:async\s+)?[\w<>\[\],.?\s]+?\s+(\w+)\s*\(")
ATTR_NAME = re.compile(r'Name\s*=\s*"([^"]+)"')
CS_STRING = re.compile(
    r"'(?:\\[^'\n]+|[^'\\\n])'|" r'"""[\s\S]*?"""|@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*[\s\S]*?\*/'
)


def loads_in_claude_code(srv: Json) -> bool:
    """A server a charter names must reach a Claude Code session.

    That is a claude_code launch (user or project scope), a claude.ai connector, a client built-in,
    or an agent-inline server (its launch lives in the charter itself).
    """
    return "claude_code" in clients_of(srv) or str(srv.get("scope") or "") in ("connector", "builtin", AGENT)


def _charter_ref(
    idx: Index, cname: str, ch: dict[str, Any], ref: str, named: dict[tuple[str, str], set[str]] | None
) -> list[Finding]:
    """One name a charter writes: it parses, resolves, loads in Claude Code and is not parked.

    `named` is given for a `tools:` name (None for `disallowedTools:`): a resolved one is recorded
    there for the profile comparison and checked for loading and parking.
    """
    m = MCP_REF.fullmatch(ref)
    if not m:
        return [Finding(f"charter-unparsed {cname} {ref}", f"CHARTER {ch['file']}: cannot parse '{ref}'")]
    prob = ref_problem(idx, m.group(1), m.group(2))
    if prob:
        return [Finding(f"charter-unknown {cname} {ref}", f"CHARTER {ch['file']} names {ref}: {prob}")]
    kind, server, td = idx.resolve(m.group(1), m.group(2))
    if named is None or kind != "ok" or server is None or td is None:
        return []
    named.setdefault((server, m.group(2)), set()).add(cname)
    out: list[Finding] = []
    srv = idx.servers[server]
    if not loads_in_claude_code(srv):
        msg = (
            f"CHARTER {ch['file']} names {ref}, but server '{server}' has no claude_code launch "
            f"(scope {srv.get('scope')}): the agent never receives it"
        )
        out.append(Finding(f"charter-unloadable {cname} {ref}", msg))
    if td.get("tier") == "parked":
        msg = f"CHARTER {ch['file']} names {ref}, which is PARKED (its toolset is off by default)"
        out.append(Finding(f"charter-parked {cname} {ref}", msg))
    return out


def charter_findings(idx: Index, charters: Charters, manifest: str | None = None) -> list[Finding]:
    """Charters against the catalog, both ways.

    Every MCP name a charter writes resolves, loads in Claude Code and is not parked; and each
    tool's `profiles` is EXACTLY the set of charters naming it in `tools:`. `manifest` is the
    charter manifest's path as a message names it.
    """
    where = f"in {manifest}" if manifest else "(mcp-catalog.toml names no charter manifest)"
    out: list[Finding] = []
    named: dict[tuple[str, str], set[str]] = {}
    for cname, ch in charters.items():
        for field in ("tools", "disallowed"):
            for ref in ch[field]:
                out += _charter_ref(idx, cname, ch, ref, named if field == "tools" else None)
    for server, srv in idx.servers.items():
        for tool, td in tools_of(srv).items():
            want = set((td or {}).get("profiles") or [])
            have = named.get((server, tool), set())
            ref = idx.ref(server, tool)
            for c in sorted(want - set(charters)):
                msg = f"CATALOG {server}/{tool}: profile '{c}' is no charter {where}"
                out.append(Finding(f"profile-unknown {ref} {c}", msg))
            for c in sorted((want & set(charters)) - have):
                msg = (
                    f"CATALOG {server}/{tool} lists profile '{c}' but {charters[c]['file']} "
                    f"`tools:` does not name {ref}"
                )
                out.append(Finding(f"profile-unrendered {ref} {c}", msg))
            for c in sorted(have - want):
                msg = f"CHARTER {charters[c]['file']} names {ref} but the catalog's profiles for it omit '{c}'"
                out.append(Finding(f"charter-profile {c} {ref}", msg))
    return out


def hook_findings(idx: Index, layout: Layout) -> list[Finding]:
    """Every literal `mcp__` name in the layout's hook files resolves.

    A glob that matches no file is `Blind`: a moved hook directory must not read as hooks that name
    nothing.
    """
    files: set[pathlib.Path] = set()
    for g in layout.hooks:
        matched = {p for p in layout.root.glob(g) if p.is_file()}
        if not matched:
            raise Blind(f"hooks glob '{g}' matches no file under {layout.root}")
        files |= matched
    out: list[Finding] = []
    for path in sorted(files):
        rel = layout.rel(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        out += ref_findings(idx, text, f"hook-unknown {rel}", f"HOOK {rel}")
    return out


def snake(name: str) -> str:
    """`PascalCase` -> `snake_case`, as the C# MCP SDK names a tool method."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def blank_strings(text: str) -> str:
    """C# char and string literals and comments overwritten with spaces, newlines kept.

    Offsets are unchanged, so a match in the blanked text indexes the original, but prose inside a
    `Description("...")` can no longer look like a method signature.
    """
    return CS_STRING.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def csharp_tools(src_root: pathlib.Path) -> dict[str, str]:
    """{tool name: toolset} for every `[McpServerTool]` method under `src_root`.

    The toolset is the first directory under `src_root` (the project), lower-cased, after its last
    `.` (`Servers.Files` -> `files`); a file directly under `src_root` takes `src_root`'s own name.
    """
    if not src_root.is_dir():
        raise Blind(f"source path {src_root} is not a directory")
    out: dict[str, str] = {}
    for cs in sorted(src_root.rglob("*.cs")):
        parts = cs.relative_to(src_root).parts
        if any(part in ("bin", "obj") for part in parts):
            continue
        proj = parts[0] if len(parts) > 1 else src_root.name
        toolset = proj.rsplit(".", 1)[-1].lower()
        text = cs.read_text(encoding="utf-8", errors="replace")
        code = blank_strings(text)
        for m in TOOL_ATTR.finditer(code):
            explicit = ATTR_NAME.search(text[m.start(1) : m.end(1)] if m.group(1) is not None else "")
            meth = TOOL_METHOD.search(code, m.end())
            if explicit:
                out[explicit.group(1)] = toolset
            elif meth:
                out[snake(meth.group(1))] = toolset
    return out


def _source_root(server: str, raw: str, vars_: Vars | None) -> str:
    """One `source.path` entry, its `{placeholders}` expanded; anything that cannot expand is `Blind`."""
    if "{" in raw and vars_ is None:
        raise Blind(f"source path {raw} for server {server} has placeholders and no values were given")
    try:
        rel = expand(raw, vars_) if vars_ is not None and "{" in raw else raw
    except (RecursionError, UnicodeDecodeError) as exc:  # a self-referencing or undecodable var
        raise Blind(f"source path {raw} for server {server} does not expand: {type(exc).__name__}") from exc
    if not rel.strip():  # an empty value would make the repository root itself a "source root"
        raise Blind(f"source path {raw} for server {server} expands to nothing")
    return rel


def snapshot_tools(path: pathlib.Path, toolset_meta: str) -> list[tuple[str, str]]:
    """[(tool name, toolset)] in a committed `tools/list` snapshot, in file order (repeats kept).

    The file is a `tools/list` result, `{"tools": [...]}`. Each tool's toolset is the string at
    `_meta[toolset_meta]`: a server whose served names come from CONFIGURATION (a kit server that
    prefixes its tools per consumer) has no source a scan could read them from, so its contract
    snapshot is the served set. Unreadable, not that shape, no tools, or a tool with no name or no
    toolset is `Blind`: the check cannot place that tool, which is never the same as it not being served.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise Blind(f"source snapshot {path} does not exist") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Blind(f"source snapshot {path} is unreadable: {type(exc).__name__}") from exc
    tools = data.get("tools") if isinstance(data, dict) else None
    if not isinstance(tools, list) or not tools:
        raise Blind(f"source snapshot {path} holds no tools/list result (a non-empty `tools` list)")
    out: list[tuple[str, str]] = []
    for i, tool in enumerate(tools):
        name = tool.get("name") if isinstance(tool, dict) else None
        meta = tool.get("_meta") if isinstance(tool, dict) else None
        toolset = meta.get(toolset_meta) if isinstance(meta, dict) else None
        if not isinstance(name, str) or not name:
            raise Blind(f"source snapshot {path} tool #{i} has no name")
        if not isinstance(toolset, str) or not toolset:
            raise Blind(f"source snapshot {path} tool {name} has no _meta[{toolset_meta!r}] toolset")
        out.append((name, toolset))
    return out


def source_tools(
    server: str, src: Json, root: pathlib.Path, vars_: Vars | None
) -> tuple[dict[str, str], list[Finding]]:
    """({tool: toolset} over every source root of `server`, a finding per tool served twice).

    `kind: csharp`: `path` is one root or a list (a server composed from its own tree and a kit
    consumed by source); each must hold at least one `[McpServerTool]`. `kind: snapshot`: `path` is
    one or more `tools/list` snapshot files, the toolset read from `_meta[toolset_meta]`. Every entry
    expands its `{placeholders}`; a root or file that is missing or empty is `Blind` -- the check
    cannot see that tree, which is never the same as it serving nothing.
    """
    paths = src["path"] if isinstance(src["path"], list) else [src["path"]]
    code: dict[str, str] = {}
    where: dict[str, str] = {}
    dupes: list[Finding] = []
    for raw in paths:
        rel = _source_root(server, raw, vars_)
        if src.get("kind") == "snapshot":
            found = snapshot_tools(root / rel, src["toolset_meta"])
        else:
            tree = csharp_tools(root / rel)
            if not tree:
                raise Blind(f"no [McpServerTool] methods under {raw} for server {server}")
            found = list(tree.items())
        for tool, toolset in found:
            if tool in code:
                msg = f"SOURCE {where[tool]} and {raw} both serve '{tool}' for server {server}: the gateway gets two"
                dupes.append(Finding(f"source-duplicate {server}/{tool}", msg))
                continue  # the first entry listed keeps it: one finding, not a toolset echo of it
            code[tool], where[tool] = toolset, raw
    return code, dupes


def source_findings(idx: Index, root: pathlib.Path, vars_: Vars | None = None) -> list[Finding]:
    """A server with a `source:` serves exactly its catalog tools, each in its declared toolset."""
    out: list[Finding] = []
    for server, srv in idx.servers.items():
        src = srv.get("source")
        if not src:
            continue
        code, dupes = source_tools(server, src, root, vars_)
        out += dupes
        label = " + ".join(src["path"]) if isinstance(src["path"], list) else src["path"]
        cat = tools_of(srv)
        for tool in sorted(set(code) - set(cat)):
            msg = f"SOURCE {label} serves '{tool}' (toolset {code[tool]}) but catalog server {server} lacks it"
            out.append(Finding(f"source-uncatalogued {server}/{tool}", msg))
        for tool, td in sorted(cat.items()):
            retired = td.get("tier") == "retired"
            if tool not in code and not retired:
                msg = f"CATALOG {server}/{tool} is not served by {label} (mark it retired)"
                out.append(Finding(f"source-missing {server}/{tool}", msg))
            elif tool in code and retired:
                msg = f"CATALOG {server}/{tool} is retired but {label} still serves it"
                out.append(Finding(f"source-retired {server}/{tool}", msg))
            elif tool in code and td.get("toolset") != code[tool]:
                msg = f"CATALOG {server}/{tool} toolset {td.get('toolset')!r} != source project {code[tool]!r}"
                out.append(Finding(f"source-toolset {server}/{tool}", msg))
    return out


def launch_key(spec: Json) -> str:
    """A launch's identity for the one-launcher rule: type, command, args, url; slashes and case folded."""
    keep = {k: spec.get(k) for k in ("type", "command", "args", "url")}
    return json.dumps(keep, sort_keys=True).replace("\\\\", "/").casefold()


def convention_findings(idx: Index) -> list[Finding]:
    """One launcher per server unless `launch_differs` says why; owned tools named and annotated."""
    out: list[Finding] = []
    for server, srv in idx.servers.items():
        clients = clients_of(srv)
        differs = len({launch_key(s) for s in clients.values()}) > 1
        if differs and not srv.get("launch_differs"):
            msg = (
                f"CONVENTION {server}: launched differently per client ({', '.join(clients)}) -- one launcher "
                "per server, or a `launch_differs: <reason>` when the split is by design"
            )
            out.append(Finding(f"dup-launcher {server}", msg))
        elif srv.get("launch_differs") and not differs:
            msg = f"CATALOG {server}: launch_differs is set but its clients launch identically -- delete the exemption"
            out.append(Finding(f"launch-differs-unused {server}", msg))
        tools = tools_of(srv)
        for tool, td in tools.items():
            for old in td.get("renamed_from") or []:
                if old in tools:
                    msg = f"CATALOG {server}/{tool} renamed_from '{old}', which is still a tool"
                    out.append(Finding(f"renamed-collision {server}/{old}", msg))
            if not srv.get("owned") or td.get("tier") == "retired":
                continue
            if not NEW_NAME.match(tool):
                msg = f"CONVENTION {server}/{tool}: not <domain>_<verb>_<noun>"
                out.append(Finding(f"convention-name {server}/{tool}", msg))
            if "read_only" not in td:
                msg = f"CONVENTION {server}/{tool}: read_only undeclared"
                out.append(Finding(f"convention-annotation {server}/{tool} read_only", msg))
            elif td["read_only"] is False and "destructive" not in td:
                msg = f"CONVENTION {server}/{tool}: not read-only and destructive undeclared"
                out.append(Finding(f"convention-annotation {server}/{tool} destructive", msg))
    return out
