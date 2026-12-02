"""Live client configs against the render: Claude Code's `~/.claude.json` and Claude Desktop's config.

Top-level `mcpServers` carry the user-scope servers. Claude Code's project-scope servers come from
`~/.claude.json` `projects.<path>.mcpServers` (a worktree under `<repo>/.claude/worktrees/` counts as
its repo) and from the `.mcp.json` of every repository under `repos_root` and every project the
config lists. Messages carry catalog values only: a live arg, env or header VALUE is never printed.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import TYPE_CHECKING

from mcp_catalog.catalog import Index, Json, clients_of
from mcp_catalog.errors import Blind, Finding
from mcp_catalog.render import render

if TYPE_CHECKING:
    from mcp_catalog.layout import Vars


def desktop_config(home: pathlib.Path, platform: str | None = None, appdata: str | None = None) -> pathlib.Path:
    """Where Claude Desktop keeps its config on `platform` (this one, read at call time, by default)."""
    platform = platform or sys.platform
    if platform == "win32":
        base = pathlib.Path(appdata) if appdata else home / "AppData" / "Roaming"
    elif platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = home / ".config"
    return base / "Claude" / "claude_desktop_config.json"


def user_desktop_config(home: pathlib.Path, platform: str | None = None) -> pathlib.Path:
    """This user's Claude Desktop config: `desktop_config` with `%APPDATA%` from the environment."""
    return desktop_config(home, platform, os.environ.get("APPDATA"))


def read_json(path: pathlib.Path, what: str) -> Json:
    """A JSON object from `path` (a BOM is accepted); unreadable or not an object is `Blind`."""
    data = read_json_if_present(path, what)
    if data is None:
        raise Blind(f"cannot read {what} ({path}): it does not exist")
    return data


def read_json_if_present(path: pathlib.Path, what: str) -> Json | None:
    """`read_json`, but None for a file that does not exist.

    Only the read's own FileNotFoundError says so: `Path.exists()` is False on ANY stat error (a
    denied permission), which would read a config nobody could open as absent, and so as clean.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Blind(f"cannot read {what} ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise Blind(f"{what} ({path}) is not a JSON object")
    return data


def project_name(path: str) -> str:
    """The repository a Claude Code project path belongs to; a worktree counts as its repository."""
    p = pathlib.PurePath(path.replace("\\", "/"))
    parts = p.parts
    for i in range(len(parts) - 2):
        if parts[i + 1 : i + 3] == (".claude", "worktrees"):
            return parts[i]
    return p.name


def _norm(v: str) -> str:
    return v.replace("\\", "/").casefold()


def _diffs(want: Json, got: Json) -> list[str]:
    got_type = got.get("type") or ("http" if "url" in got else "stdio")
    diffs = []
    if got_type != want["type"]:
        diffs.append(f"type {got_type} != {want['type']}")
    elif want["type"] == "stdio":
        if _norm(str(got.get("command", ""))) != _norm(want["command"]):
            diffs.append(f"command differs (catalog: {want['command']})")
        gargs = [str(a) for a in got.get("args") or []]
        if len(gargs) != len(want["args"]):
            diffs.append(f"{len(gargs)} args, catalog renders {len(want['args'])}")
        for i, (g, w) in enumerate(zip(gargs, want["args"], strict=False)):
            if _norm(g) != _norm(w):
                diffs.append(f"arg[{i}] differs (catalog: {w})")
    else:
        if got.get("url") != want["url"]:
            diffs.append(f"url differs (catalog: {want['url']})")
        gh = set((got.get("headers") or {}).keys())
        if gh != set(want["headers"]):
            diffs.append(f"header names {sorted(gh)} != catalog {sorted(want['headers'])}")
    genv = set((got.get("env") or {}).keys())
    miss = set(want["env"]) - genv
    extra = genv - set(want["env"]) - set(want["env_optional"])
    if miss:
        diffs.append(f"env lacks {sorted(miss)}")
    if extra:
        diffs.append(f"env carries undeclared {sorted(extra)}")
    return diffs


def compare_servers(
    idx: Index, client: str, live: Json, expected: Json, *, where: str, vars_: Vars, uncatalogued: bool = True
) -> list[Finding]:
    """One client's configured servers (`live`) against the servers the catalog expects there."""
    out: list[Finding] = []
    if uncatalogued:
        for name in sorted(set(live) - set(expected)):
            srv = idx.servers.get(name)
            if srv is not None:
                msg = (
                    f"CLIENT {client}: server '{name}' is configured user-wide ({where}) "
                    f"but the catalog scopes it {srv.get('scope')}"
                )
                out.append(Finding(f"client-scope {client} {name}", msg))
            else:
                msg = f"CLIENT {client}: server '{name}' is configured but not in the catalog"
                out.append(Finding(f"client-uncatalogued {client} {name}", msg))
    for name, spec in sorted(expected.items()):
        if name not in live:
            out.append(
                Finding(
                    f"client-missing {client} {name}",
                    f"CLIENT {client}: catalog server '{name}' is not configured ({where})",
                )
            )
            continue
        for d in _diffs(render(spec, vars_.copy()), live[name]):
            out.append(Finding(f"client-drift {client} {name} {d.split(' ')[0]}", f"CLIENT {client} {name}: {d}"))
    return out


def client_findings(
    idx: Index, configs: dict[str, pathlib.Path], vars_: Vars, notes: list[str] | None = None
) -> list[Finding]:
    """Each client config (`{client: path}`) against the render of the catalog's user-scope servers.

    An absent config is read as empty; one that exists and cannot be read is `Blind`. An absent
    config with nothing expected in it is named in `notes`: its extras were not looked for.
    """
    out: list[Finding] = []
    for client, path in configs.items():
        # absent is a fact (the client is not installed, or configures nothing), not blindness: each
        # server the catalog expects there is then missing, and with none expected there is no
        # finding; a config that exists but cannot be read is still `Blind`
        read = read_json_if_present(path, f"{client} config")
        absent = read is None
        data: Json = read or {}
        expected = {
            s: srv["clients"][client]
            for s, srv in idx.servers.items()
            if client in clients_of(srv) and srv.get("scope") == "user"
        }
        where = f"{path} does not exist" if absent else str(path)
        if absent and not expected and notes is not None:
            notes.append(f"{client}: {path} does not exist (nothing expected there; extras not looked for)")
        out += compare_servers(idx, client, data.get("mcpServers") or {}, expected, where=where, vars_=vars_)
        if client == "claude_code":
            out += project_findings(idx, data, vars_)
    return out


def _project_sources(code_cfg: Json, repos_root: str) -> list[tuple[str, str, Json]]:
    sources: list[tuple[str, str, Json]] = []
    projects: Json = code_cfg.get("projects") or {}
    for ppath, pdata in sorted(projects.items()):
        servers = (pdata or {}).get("mcpServers") or {}
        if servers:
            sources.append((project_name(ppath), f"~/.claude.json projects[{ppath}]", servers))
    mcp_jsons = {mj.resolve(): mj for mj in pathlib.Path(repos_root).glob("*/.mcp.json")}
    for ppath in projects:
        mj = pathlib.Path(ppath.replace("\\", "/")) / ".mcp.json"
        if mj.is_file():
            mcp_jsons.setdefault(mj.resolve(), mj)
    for _, mj in sorted(mcp_jsons.items()):
        servers = read_json(mj, "project .mcp.json").get("mcpServers") or {}
        if servers:
            sources.append((project_name(mj.parent.as_posix()), mj.as_posix(), servers))
    return sources


def project_findings(idx: Index, code_cfg: Json, vars_: Vars) -> list[Finding]:
    """Project-scope servers against the catalog, both ways.

    Each configured project server is a catalog server scoped `project:<repo>`, launched as rendered;
    each catalog project server is configured for its repository somewhere.
    """
    out: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for repo, where, servers in _project_sources(code_cfg, vars_.value("repos_root")):
        label = f"claude_code@{repo}"
        expected = {
            s: srv["clients"]["claude_code"]
            for s, srv in idx.servers.items()
            if srv.get("scope") == f"project:{repo}" and "claude_code" in clients_of(srv)
        }
        for name in sorted(set(servers) - set(expected)):
            srv = idx.servers.get(name)
            if srv is None:
                msg = f"CLIENT {label}: server '{name}' is configured ({where}) but not in the catalog"
                out.append(Finding(f"client-uncatalogued {label} {name}", msg))
            else:
                msg = (
                    f"CLIENT {label}: server '{name}' is configured for project {repo} ({where}) "
                    f"but the catalog scopes it {srv.get('scope')}"
                )
                out.append(Finding(f"client-scope {label} {name}", msg))
        present = {n: s for n, s in expected.items() if n in servers}
        seen |= {(repo, n) for n in present}
        out += compare_servers(idx, label, servers, present, where=where, vars_=vars_, uncatalogued=False)
    for s, srv in sorted(idx.servers.items()):
        scope = str(srv.get("scope") or "")
        repo = scope.removeprefix("project:")
        if scope.startswith("project:") and "claude_code" in clients_of(srv) and (repo, s) not in seen:
            msg = (
                f"CLIENT claude_code@{repo}: catalog server '{s}' is configured in no "
                f"~/.claude.json project or .mcp.json for {repo}"
            )
            out.append(Finding(f"client-missing claude_code@{repo} {s}", msg))
    return out
