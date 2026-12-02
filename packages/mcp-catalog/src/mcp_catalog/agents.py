"""Agent charters (Claude Code subagent files) and the servers the catalog loads inline in them.

A charter is a markdown file with YAML frontmatter; its `tools:` names the tools the subagent gets.
A `scope: agent` server is in no client config: each charter that one of its tools' `profiles`
names gets the server INLINE in its `mcpServers:` frontmatter. The source charter never carries
that block -- `render_charter` splices it in at install time, so the catalog stays the one source.
"""

from __future__ import annotations

import json
import pathlib
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import yaml

from mcp_catalog.catalog import AGENT, Index, Json, tools_of
from mcp_catalog.errors import Blind, Finding
from mcp_catalog.render import OFF_TIERS, render

if TYPE_CHECKING:
    from mcp_catalog.layout import Layout, Vars

#: A charter as read: {name: {"file": rel path, "tools": [refs], "disallowed": [refs]}}.
Charters = dict[str, dict[str, Any]]
#: Starts a stdio server and returns the tool names it serves: (argv, cwd) -> names.
#: Raises `ProbeFailed` when it does not answer, `OSError` when it cannot be started.
Probe = Callable[[Sequence[str], pathlib.Path], set[str]]
#: Token shapes redacted from a probe's error text before it reaches a finding.
TOKEN_SHAPE = re.compile(r"\b(gh[opsu]_|github_pat_|sk-[a-z]*-?)[A-Za-z0-9_-]{8,}")


class ProbeFailed(Exception):
    """The probed server started but did not complete the MCP handshake."""


def frontmatter(text: str, where: str) -> Json:
    """The YAML frontmatter block as a mapping ({} when there is none)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    try:
        end = next(i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---")
    except StopIteration as exc:
        raise Blind(f"{where}: frontmatter opens with --- and never closes") from exc
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise Blind(f"{where}: frontmatter does not parse as YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise Blind(f"{where}: frontmatter is not a mapping")
    return data


def tool_list(value: object, where: str) -> list[str]:
    """`tools:` as Claude Code reads it -- a comma string or a YAML list -- MCP names only."""
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, list):
        items = [str(v) for v in value]
    else:
        raise Blind(f"{where}: tools field is a {type(value).__name__}, not a string or list")
    return [t.strip() for t in items if t.strip().startswith("mcp__")]


def read_charters(layout: Layout) -> Charters:
    """Every charter the manifest lists ({} when the layout names no manifest)."""
    if layout.charters is None:
        return {}
    try:
        manifest = json.loads(layout.charters.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Blind(f"cannot read {layout.rel(layout.charters)}: {exc}") from exc
    out: Charters = {}
    for fname in manifest.get("charters") or []:
        path = layout.charters.parent / fname
        rel = layout.rel(path)
        try:
            fm = frontmatter(path.read_text(encoding="utf-8"), rel)
        except OSError as exc:
            raise Blind(f"the manifest lists {rel} but it cannot be read: {exc}") from exc
        name = str(fm.get("name") or fname.removesuffix(".md"))
        out[name] = {
            "file": rel,
            "path": path,
            "tools": tool_list(fm.get("tools"), rel),
            "disallowed": tool_list(fm.get("disallowedTools"), rel),
        }
    return out


def agent_servers(idx: Index, charter: str) -> list[tuple[str, list[str]]]:
    """[(server, [tools])] for every agent-scope server the charter's profile reaches."""
    out = []
    for name, srv in sorted(idx.servers.items()):
        if srv.get("scope") != AGENT:
            continue
        tools = sorted(
            t
            for t, td in tools_of(srv).items()
            if charter in ((td or {}).get("profiles") or []) and (td or {}).get("tier") not in OFF_TIERS
        )
        if tools:
            out.append((name, tools))
    return out


def agent_launch(idx: Index, server: str, tools: list[str], vars_: Vars) -> Json:
    """The inline launch for one charter.

    `{agent_tools}` is its tools on this server, comma-joined (so the server can filter at the
    source); `{agent_read_only}` is `true` only when every one of them is read-only.
    """
    tds = tools_of(idx.servers[server])
    v = vars_.copy()
    v["agent_tools"] = ",".join(tools)
    v["agent_read_only"] = "true" if all(tds[t].get("read_only") is True for t in tools) else "false"
    r = render(idx.servers[server]["clients"]["claude_code"], v)
    if r["type"] == "stdio":
        return {"type": r["type"], "command": r["command"], "args": r["args"]}
    return {"type": r["type"], "url": r["url"]}


def render_charter(idx: Index, text: str, where: str, vars_: Vars, mark: str) -> str:
    """The charter as installed: the source plus a rendered `mcpServers:` block before the closing `---`.

    The block opens with `mark` and holds one JSON scalar per value (valid YAML). It is re-parsed
    before it is returned, so a quoting surprise is `Blind`, never a charter that loads nothing.
    """
    fm = frontmatter(text, where)
    if "mcpServers" in fm:
        raise Blind(f"{where}: carries a hand-written mcpServers -- the catalog renders it (scope: agent)")
    servers = agent_servers(idx, str(fm.get("name") or pathlib.PurePath(where).stem))
    if not servers:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    end = next(i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---")
    want = [{name: agent_launch(idx, name, tools, vars_)} for name, tools in servers]
    block = [mark + nl, "mcpServers:" + nl]
    for entry in want:
        ((name, launch),) = entry.items()
        block.append(f"  - {name}:{nl}")
        block += [f"      {k}: {json.dumps(v, ensure_ascii=False)}{nl}" for k, v in launch.items()]
    out = "".join(lines[:end] + block + lines[end:])
    if frontmatter(out, where).get("mcpServers") != want:
        raise Blind(f"{where}: the rendered mcpServers block does not read back as rendered")
    return out


def strip_rendered(text: str, mark: str) -> str:
    """The inverse of `render_charter`: the installed charter minus its block (`mark` to the `---`)."""
    lines = text.splitlines(keepends=True)
    try:
        start = next(i for i, ln in enumerate(lines) if ln.rstrip("\r\n") == mark)
    except StopIteration:
        return text
    end = next((i for i, ln in enumerate(lines[start:], start) if ln.strip() == "---"), None)
    return text if end is None else "".join(lines[:start] + lines[end:])


def agent_findings(idx: Index, charters: Charters, vars_: Vars, mark: str) -> list[Finding]:
    """Every agent-scope server reaches some charter, and every charter renders."""
    out = []
    reached = {s for c in charters for s, _ in agent_servers(idx, c)}
    for name, srv in sorted(idx.servers.items()):
        if srv.get("scope") == AGENT and name not in reached:
            out.append(
                Finding(
                    f"agent-orphan {name}",
                    f"CATALOG {name}: scope agent, but no charter's profile names any of its tools -- it loads nowhere",
                )
            )
    for _, ch in sorted(charters.items()):
        render_charter(idx, ch["path"].read_text(encoding="utf-8"), ch["file"], vars_, mark)
    return out


def installed_findings(
    idx: Index,
    charters: Charters,
    agents_dir: pathlib.Path,
    vars_: Vars,
    mark: str,
    *,
    hint: str | None = None,
) -> list[Finding]:
    """Live: each installed `<agents_dir>/<charter>.md` equals the render of its source.

    `hint` (the layout's `install_hint`: what installs the charters) closes each message.
    """
    tail = f" ({hint})" if hint else ""
    out = []
    for cname, ch in sorted(charters.items()):
        want = render_charter(idx, ch["path"].read_text(encoding="utf-8"), ch["file"], vars_, mark)
        dst = agents_dir / pathlib.PurePath(ch["file"]).name
        try:
            got = dst.read_text(encoding="utf-8")
        except OSError:
            out.append(Finding(f"installed-missing {cname}", f"AGENT {cname}: {dst} is not installed{tail}"))
            continue
        if got != want:
            out.append(
                Finding(
                    f"installed-drift {cname}",
                    f"AGENT {cname}: {dst} differs from the catalog render of {ch['file']}{tail}",
                )
            )
    return out


def probe_findings(
    idx: Index, charters: Charters, vars_: Vars, probe: Probe, notes: list[str] | None = None
) -> list[Finding]:
    """Live: start every charter's inline stdio servers as rendered and compare what they serve.

    A server that does not start, or serves other names than the charter's profile, is the failure
    nothing else sees: the subagent just runs without those tools. A server it cannot start (an
    http launch) is named in `notes`, so a skip is said, never silent.
    """
    out: list[Finding] = []
    for cname in sorted(charters):
        for server, tools in agent_servers(idx, cname):
            launch = agent_launch(idx, server, tools, vars_)
            if launch["type"] != "stdio":
                if notes is not None:
                    why = f"{launch['type']}: only stdio inline servers are started"
                    notes.append(f"probe: skipped {cname}/{server} ({why})")
                continue
            key = f"{cname} {server}"
            try:
                names = probe([launch["command"], *launch["args"]], pathlib.Path(vars_.value("home")))
            except OSError as exc:
                why = exc.strerror or str(exc)
                msg = f"PROBE {cname}/{server}: the inline server could not be started ({launch['command']}): {why}"
                out.append(Finding(f"probe-failed {key}", msg))
                continue
            except ProbeFailed as exc:
                why = " | ".join(TOKEN_SHAPE.sub("[REDACTED]", str(exc)).splitlines()[:4])
                out.append(
                    Finding(f"probe-failed {key}", f"PROBE {cname}/{server}: the inline server did not answer -- {why}")
                )
                continue
            for t in sorted(set(tools) - names):
                msg = f"PROBE {cname}/{server}: does not serve '{t}' (the charter's profile names it)"
                out.append(Finding(f"probe-missing {key}/{t}", msg))
            # extras only where the launch filters at the source; an unfiltered server serves its
            # whole list and the charter's `tools:` allowlist narrows it
            args = idx.servers[server]["clients"]["claude_code"].get("args") or []
            if any("{agent_tools}" in a for a in args):
                for t in sorted(names - set(tools)):
                    msg = (
                        f"PROBE {cname}/{server}: serves '{t}', outside the charter's profile "
                        "(filter at the source failed)"
                    )
                    out.append(Finding(f"probe-extra {key}/{t}", msg))
    return out
