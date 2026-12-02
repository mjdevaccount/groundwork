"""Live hook matchers: Claude Code's `settings.json` and every active plugin's hooks.

A hook keyed on a renamed or removed tool is a guard that cannot fire, and nothing reports it.
This reads every matcher that fires in a user-scope session -- `~/.claude/settings.json`, each
enabled plugin's user-scope install, and the account-synced plugins -- plus the literal `mcp__`
names in those plugins' hook scripts, and resolves each against the catalog.
"""

from __future__ import annotations

import pathlib

from mcp_catalog.catalog import MCP_REF, Index, Json, ref_findings, ref_problem
from mcp_catalog.clients import read_json
from mcp_catalog.errors import Blind, Finding

#: Hook script files whose literal `mcp__` names are checked.
PLUGIN_HOOK_SCRIPTS = ("*.py", "*.js", "*.mjs", "*.sh", "*.ps1")


def matchers(idx: Index, hooks: Json, label: str, where: str) -> list[Finding]:
    """A finding for every unresolved `mcp__` name in a `{event: [{matcher: ...}]}` hook mapping."""
    out: list[Finding] = []
    for event, entries in sorted((hooks or {}).items()):
        for entry in entries or []:
            for m in MCP_REF.finditer(str((entry or {}).get("matcher") or "")):
                prob = ref_problem(idx, m.group(1), m.group(2))
                if prob:
                    msg = f"MATCHER {where} {event}: {m.group(0)}: {prob}"
                    out.append(Finding(f"matcher-unknown {label}{event} {m.group(0)}", msg))
    return out


def plugin_roots(home: pathlib.Path, settings: Json) -> tuple[dict[str, pathlib.Path], list[Finding]]:
    """({plugin key: root}, findings) for every plugin whose hooks fire in a user-scope session.

    Each `true` key of `enabledPlugins`, resolved through `installed_plugins.json` to its user-scope
    install, plus every directory under `plugins/synced/<account>/`. An enabled key that resolves
    to nothing is a finding; an index this cannot read while anything is enabled is `Blind`.
    """
    base = home / ".claude" / "plugins"
    roots: dict[str, pathlib.Path] = {}
    out: list[Finding] = []
    enabled = sorted(k for k, v in (settings.get("enabledPlugins") or {}).items() if v is True)
    if enabled:
        inst = base / "installed_plugins.json"
        if not inst.exists():
            raise Blind(f"{len(enabled)} plugin(s) enabled in settings.json but {inst} does not exist")
        plugins = read_json(inst, "installed_plugins.json").get("plugins")
        if not isinstance(plugins, dict):
            raise Blind(f"{inst} has no 'plugins' mapping: its layout changed, so enabled plugins cannot be resolved")
        for key in enabled:
            paths = [
                e["installPath"]
                for e in plugins.get(key) or []
                if isinstance(e, dict) and e.get("scope") == "user" and e.get("installPath")
            ]
            if paths:
                roots[key] = pathlib.Path(paths[-1])
            else:
                msg = (
                    f"PLUGIN {key}: enabled in settings.json but installed_plugins.json "
                    "has no user-scope install for it"
                )
                out.append(Finding(f"plugin-unresolved {key}", msg))
    # the manifest is optional (a plugin's hooks are found from its folder), so every directory counts
    for d in sorted(base.glob("synced/*/*")):
        if d.is_dir():
            roots[f"{d.name}@synced"] = d
    return roots, out


def _events(key: str, data: object, where: str) -> Json:
    if isinstance(data, dict) and isinstance(data.get("hooks"), dict):
        data = data["hooks"]
    if not isinstance(data, dict):
        raise Blind(f"plugin {key}: hook config {where} is not a mapping")
    return data


def plugin_hook_configs(key: str, root: pathlib.Path) -> list[tuple[str, Json]]:
    """(where, {event: [entries]}) for each hook config a plugin declares.

    `hooks/hooks.json`, and `plugin.json`'s `hooks` -- inline (an event mapping, or wrapped in
    `{"hooks": ...}`) or a path or list of paths relative to the plugin root.
    """

    def resolve(rel: str) -> pathlib.Path:
        return root / rel.replace("${CLAUDE_PLUGIN_ROOT}", "").lstrip("/\\")

    def from_file(rel: str) -> tuple[str, Json]:
        path = resolve(rel)
        return path.as_posix(), _events(key, read_json(path, f"plugin {key} hook config"), path.as_posix())

    configs: list[tuple[str, Json]] = []
    seen: set[pathlib.Path] = set()
    hj = root / "hooks" / "hooks.json"
    if hj.exists():
        configs.append(from_file("hooks/hooks.json"))
        seen.add(hj.resolve())
    pj = root / ".claude-plugin" / "plugin.json"
    declared = read_json(pj, f"plugin {key} plugin.json").get("hooks") if pj.exists() else None
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, list):
        for rel in declared:
            if not isinstance(rel, str):
                raise Blind(f"plugin {key}: plugin.json hooks lists a non-path {rel!r}")
            if resolve(rel).resolve() not in seen:
                configs.append(from_file(rel))
    elif declared is not None:
        where = f"{pj.as_posix()} (inline)"
        configs.append((where, _events(key, declared, where)))
    return configs


def plugin_findings(idx: Index, roots: dict[str, pathlib.Path]) -> list[Finding]:
    """Each plugin's hook matchers and the literal `mcp__` names in its hook scripts."""
    out: list[Finding] = []
    for key, root in sorted(roots.items()):
        if not root.is_dir():
            out.append(
                Finding(f"plugin-missing {key}", f"PLUGIN {key}: enabled, but its install path {root} does not exist")
            )
            continue
        for where, hooks in plugin_hook_configs(key, root):
            out += matchers(idx, hooks, f"plugin:{key} ", where)
        hdir = root / "hooks"
        scripts = (
            sorted({p for g in PLUGIN_HOOK_SCRIPTS for p in hdir.rglob(g) if p.is_file()}) if hdir.is_dir() else []
        )
        for path in scripts:
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            out += ref_findings(idx, text, f"plugin-hook-unknown {key} {rel}", f"PLUGIN {key} {rel}")
    return out


def matcher_findings(idx: Index, settings: pathlib.Path, home: pathlib.Path | None = None) -> list[Finding]:
    """`settings.json`'s hook matchers, then (with `home`) every active plugin's hooks."""
    data = read_json(settings, "Claude Code settings")
    out = matchers(idx, data.get("hooks") or {}, "", str(settings))
    if home is not None:
        roots, unresolved = plugin_roots(home, data)
        out += unresolved + plugin_findings(idx, roots)
    return out
