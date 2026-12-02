"""Run every check over one repository's layout and judge the result against the baseline.

Repo mode (CI) checks the catalog's schema, charters, hook files, C# sources, conventions and
agent-inline renders. `Live` adds what only the workstation has: client configs, hook matchers and
plugins, installed charters, the inline-server probe and each gateway's served profile.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import sys
from collections.abc import Callable, Sequence

from mcp_catalog import agents, baseline, clients, gateway, plugins, rules
from mcp_catalog.catalog import Index, load_catalog, schema_findings, tools_of
from mcp_catalog.clients import desktop_config
from mcp_catalog.errors import EXIT_CLEAN, EXIT_FINDINGS, Finding
from mcp_catalog.layout import Layout, Vars, layout_vars

#: An extra check a caller runs after the built-in ones: (index, layout) -> findings.
Check = Callable[[Index, Layout], list[Finding]]


@dataclasses.dataclass(frozen=True)
class Live:
    """The workstation inputs of a live run."""

    configs: dict[str, pathlib.Path]
    settings: pathlib.Path
    home: pathlib.Path | None = None
    agents_dir: pathlib.Path | None = None
    probe: agents.Probe | None = None
    gateway_read: gateway.Reader | None = None


def live_inputs(home: pathlib.Path, probe: agents.Probe | None = None, platform: str = sys.platform) -> Live:
    """The standard live inputs under `home` (the agents directory included)."""
    return Live(
        configs={
            "claude_code": home / ".claude.json",
            "claude_desktop": desktop_config(home, platform, os.environ.get("APPDATA")),
        },
        settings=home / ".claude" / "settings.json",
        home=home,
        agents_dir=home / ".claude" / "agents",
        probe=probe,
    )


def run(
    layout: Layout, live: Live | None = None, vars_: Vars | None = None, extra: Sequence[Check] = ()
) -> list[Finding]:
    """Every finding, in check order. A schema violation stops the rest (they assume its shape)."""
    vars_ = vars_ if vars_ is not None else layout_vars(layout)
    cat = load_catalog(layout.catalog)
    found = schema_findings(cat)
    if found:
        return found
    idx = Index(cat)
    charters = agents.read_charters(layout)
    found += rules.charter_findings(idx, charters)
    found += rules.hook_findings(idx, layout)
    found += rules.source_findings(idx, layout.root)
    found += rules.convention_findings(idx)
    found += agents.agent_findings(idx, charters, vars_, layout.agent_mark)
    for check in extra:
        found += check(idx, layout)
    if live is not None:
        found += clients.client_findings(idx, live.configs, vars_)
        found += plugins.matcher_findings(idx, live.settings, live.home)
        if live.agents_dir is not None:
            found += agents.installed_findings(idx, charters, live.agents_dir, vars_, layout.agent_mark)
        if live.probe is not None:
            found += agents.probe_findings(idx, charters, vars_, live.probe)
        read = live.gateway_read or gateway.git_reader(vars_.value("repos_root"))
        found += gateway.gateway_findings(idx.servers, read)
    return found


def _header(path: pathlib.Path) -> str:
    if not path.exists():
        return baseline.BASELINE_HEADER
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = "".join(ln if ln.endswith("\n") else ln + "\n" for ln in lines if ln.lstrip().startswith("#"))
    return kept or baseline.BASELINE_HEADER


@dataclasses.dataclass(frozen=True)
class CheckOptions:
    """How `check` treats the baseline."""

    prune: bool = False
    write: bool = False
    against: str | None = None


def check(
    layout: Layout,
    live: Live | None = None,
    opts: CheckOptions = CheckOptions(),
    *,
    vars_: Vars | None = None,
    extra: Sequence[Check] = (),
    out: Callable[[str], None] = print,
) -> int:
    """Run, judge against the baseline, print the findings and a summary; 0 clean, 1 findings."""
    found = run(layout, live, vars_, extra)
    bpath = layout.baseline
    held_keys = baseline.read_baseline(bpath)
    base_keys = sorted({f.key for f in found if not f.key.startswith(baseline.UNBASELINED)})
    if opts.against and bpath is not None:
        found = found + baseline.baseline_growth(layout.root, layout.rel(bpath), opts.against)
    if opts.write and bpath is not None:
        grow = sorted(set(base_keys) - set(held_keys))
        if bpath.exists() and grow:
            out(f"REFUSED: --write-baseline would ADD {len(grow)} key(s); the baseline only shrinks. Fix these:")
            for k in grow:
                out(f"  {k}")
            return EXIT_FINDINGS
        baseline.write_baseline(bpath, base_keys, _header(bpath))
        out(f"wrote {layout.rel(bpath)}: {len(base_keys)} key(s)")
        return EXIT_CLEAN
    new, stale, held = baseline.judge(found, held_keys)
    if opts.prune and stale and bpath is not None:
        baseline.write_baseline(bpath, [k for k in held_keys if k not in set(stale)], _header(bpath))
        out(f"pruned {len(stale)} stale baseline line(s)")
        stale = []
    for f in new:
        out(f.message)
    for k in stale:
        out(f"BASELINE STALE: '{k}' is no longer found -- delete the line (--prune-baseline)")
    cat = load_catalog(layout.catalog)
    servers = cat.get("servers") or {}
    n_tools = sum(len(tools_of(s)) for s in servers.values())
    mode = "repo + live clients/matchers" if live else "repo (clients: run --live on the workstation)"
    out(
        f"catalog: {len(servers)} servers, {n_tools} tools | {len(new)} finding(s), "
        f"{len(stale)} stale baseline line(s), {held} baselined | {mode}"
    )
    return EXIT_FINDINGS if new or stale else EXIT_CLEAN
