"""The usage meter: which configured servers and catalog tools are used, which fail, which never load.

Every verdict is made in `assess`, from a `usage_scan.Scan` and the configured servers:

* a non-shell tool failing at least `FAIL_RATE` of at least `FAIL_MIN_CALLS` rated calls
  (shell tools are never judged: their `is_error` means "exited nonzero", often by design);
* a configured server called zero times -- user-level ones are a tax on every request (their tool
  lists load in every session), project-scoped ones only clutter;
* a configured server that did not load in at least `LOAD_FAIL_RATE` of at least `LOAD_FAIL_MIN`
  sessions that tried (the session just lacks its tools, and nothing else reports it);
* a catalog `tier: core` tool called zero times in the tool window.

A config or catalog that cannot be read is a finding ("UNKNOWN, not zero"), never an empty set.
"""

from __future__ import annotations

import json
import pathlib
import sys
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from mcp_catalog.catalog import Json, load_catalog
from mcp_catalog.clients import desktop_config
from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS, Blind
from mcp_catalog.usage_scan import SHELL_TOOLS, Scan, canon_server, scan, server_of

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

#: Scopes whose servers load in every session (and so are paid for on every request).
USER_SCOPES = frozenset({"global", "desktop"})
FAIL_RATE = 0.25
FAIL_MIN_CALLS = 8
LOAD_FAIL_RATE = 0.10
LOAD_FAIL_MIN = 5
#: (canonical server, tool) -> tier.
Tiers = dict[tuple[str, str], str]


def configured_servers(cfg_path: pathlib.Path, top_scope: str = "global") -> tuple[dict[str, str], str | None]:
    """({server: scope}, error): top-level servers get `top_scope`, project ones `project:<path>`.

    Never raises: an unreadable config is an empty mapping AND an error, so the caller reports
    "unknown" instead of "nothing is configured".
    """
    try:
        d = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, str(e)[:60]
    if not isinstance(d, dict):
        return {}, "config is not a JSON object"
    out = dict.fromkeys(d.get("mcpServers") or {}, top_scope)
    for path, proj in (d.get("projects") or {}).items():
        for n in (proj.get("mcpServers") or {}) if isinstance(proj, dict) else {}:
            out.setdefault(n, f"project:{path}")
    return out, None


def read_configs(
    claude_cfg: pathlib.Path, desktop_cfg: pathlib.Path
) -> tuple[dict[str, set[str]], dict[str, str], list[str]]:
    """({canonical server: {scopes}}, {config: status}, [errors]) over both client configs.

    A missing desktop config is a fact (no desktop app), not an error; an unreadable one is.
    """
    roster: defaultdict[str, set[str]] = defaultdict(set)
    status: dict[str, str] = {}
    errors: list[str] = []
    for label, path, scope, may_be_absent in (
        ("claude.json", claude_cfg, "global", False),
        ("desktop", desktop_cfg, "desktop", True),
    ):
        if may_be_absent and not path.exists():
            status[label] = "absent"
            continue
        names, err = configured_servers(path, scope)
        if err:
            status[label] = "error: " + err
            errors.append(f"could not read {path.name} ({err}) -- dead-server tax UNKNOWN, not zero")
            continue
        status[label] = f"ok ({len(names)} server(s))"
        for n, sc in names.items():
            roster[canon_server(n)].add(sc)
    return dict(roster), status, errors


def catalog_tiers(cat: Json) -> tuple[Tiers, dict[str, list[str]]]:
    """({(server, tool): tier}, {connector key: [alias servers]}) from a catalog.

    A connector's tools are keyed by its connector id (how sessions see them) and also counted
    under `claude_ai_<name>`, the other name a session may show it under. A catalog that yields no
    tiered tool at all (a renamed key, an empty `servers`) is `Blind`: it must never read as
    "ok, nothing is core", which would report every dead core tool as clean.
    """
    servers = cat.get("servers")
    if not isinstance(servers, dict):
        raise Blind("no `servers` map")
    out: Tiers = {}
    aliases: dict[str, list[str]] = {}
    for sname, s in servers.items():
        if not isinstance(s, dict):
            continue
        key = canon_server(s.get("connector_id") or sname)
        if s.get("connector_id"):
            aliases[key] = [canon_server(f"claude_ai_{sname}")]
        tools = s.get("tools")
        for tname, t in tools.items() if isinstance(tools, dict) else ():
            if isinstance(t, dict) and t.get("tier"):
                out[(key, str(tname))] = str(t["tier"])
    if not out:
        raise Blind("no tool with a `tier` under `servers`")
    return out, aliases


def judge(stats: dict[str, dict[str, int]]) -> list[str]:
    """Failing non-shell tools: the only place a failure rate becomes a verdict."""
    out = []
    for name, s in sorted(stats.items()):
        rated = s["ok"] + s["err"]
        if name not in SHELL_TOOLS and rated >= FAIL_MIN_CALLS and s["err"] / rated >= FAIL_RATE:
            out.append(f"{name} fails {s['err']}/{rated} calls ({100 * s['err'] / rated:.0f}%)")
    return out


def _names(xs: list[str], cap: int = 8) -> str:
    return ", ".join(xs[:cap]) + (f" +{len(xs) - cap} more" if len(xs) > cap else "")


def _server_findings(sc: Scan, roster: dict[str, set[str]], days: int) -> tuple[list[str], list[str]]:
    by_server: Counter[str] = Counter()
    for name, s in sc.stats.items():
        srv = server_of(name)
        if srv:
            by_server[srv] += s["ok"] + s["err"] + s["unknown"]
    out = []
    dead = sorted(n for n in roster if n not in by_server)
    dead_user = [n for n in dead if roster[n] & USER_SCOPES]
    dead_project = [n for n in dead if not roster[n] & USER_SCOPES]
    if dead_user:
        named = ", ".join(f"{n} [{'+'.join(sorted(roster[n] & USER_SCOPES))}]" for n in dead_user)
        out.append(
            f"{len(dead_user)} user-level MCP server(s) called ZERO times in {days}d: {named} "
            "-- each one's tool list is paid for on every request"
        )
    if dead_project:
        out.append(
            f"{len(dead_project)} project-scoped MCP server(s) called ZERO times in {days}d: "
            f"{', '.join(dead_project)} -- these load only in their own directory, so they cost nothing here; "
            "clutter, not tax"
        )
    for srv in sorted(roster):
        ld = sc.load.get(srv)
        if ld and ld["sessions"] and ld["lacked"] >= LOAD_FAIL_MIN and ld["lacked"] / ld["sessions"] >= LOAD_FAIL_RATE:
            code = ld["codes"].most_common(1)[0][0] if ld["codes"] else "?"
            pct = 100 * ld["lacked"] / ld["sessions"]
            out.append(
                f"{srv} did not load in {ld['lacked']}/{ld['sessions']} session(s) in {days}d "
                f"({pct:.0f}%, mostly {code}) -- its tools were missing there"
            )
    return out, dead


def assess(
    sc: Scan,
    roster: dict[str, set[str]],
    cfg_errors: list[str],
    tiers: Tiers | None,
    catalog_status: str,
    *,
    days: int,
    tool_days: int,
    aliases: dict[str, list[str]] | None = None,
) -> tuple[list[str], Json]:
    """(findings, report). `tiers` None with an `error...` status is itself a finding."""
    findings = judge(sc.stats) + cfg_errors
    server_findings, dead = _server_findings(sc, roster, days)
    findings += server_findings
    if tiers is None and catalog_status.startswith("error"):
        findings.append(f"could not read the catalog ({catalog_status[7:]}) -- core-tool check UNKNOWN, not clean")

    def calls(srv: str, tool: str) -> int:
        names = [srv, *(aliases or {}).get(srv, [])]
        return sum(sc.tools.get(f"mcp__{s}__{tool}", {}).get("calls", 0) for s in names)

    dead_core = sorted(f"{s}/{t}" for (s, t), tier in (tiers or {}).items() if tier == "core" and calls(s, t) == 0)
    if dead_core:
        per_srv = Counter(n.split("/", 1)[0] for n in dead_core)
        ranked = [f"{k} {v}" for k, v in sorted(per_srv.items(), key=lambda kv: (-kv[1], kv[0]))]
        findings.append(
            f"{len(dead_core)} core tool(s) called 0 times in {tool_days}d: {_names(ranked)} "
            "-- demote them in the catalog"
        )
    rows: list[Json] = []
    per: defaultdict[str, dict[str, Any]] = defaultdict(
        lambda: {"served": 0, "called": 0, "calls": 0, "err": 0, "last_call": None, "core": 0, "core_dead": 0}
    )
    for name, r in sc.tools.items():
        srv = server_of(name) or ""
        # a name with no tool segment (`mcp__x`) is its own tool, never a crash
        tool = name.split("__", 2)[2] if name.count("__") >= 2 else name
        rows.append(
            {
                "server": srv,
                "tool": tool,
                "calls": r["calls"],
                "err": r["err"],
                "last_call": (r["last_call"] or "")[:10] or None,
                "last_served": (r["last_served"] or "")[:10] or None,
                "tier": (tiers or {}).get((srv, tool)),
            }
        )
        a = per[srv]
        a["served"] += 1
        a["called"] += 1 if r["calls"] else 0
        a["calls"] += r["calls"]
        a["err"] += r["err"]
        if r["last_call"] and (a["last_call"] or "") < r["last_call"][:10]:
            a["last_call"] = r["last_call"][:10]
    for (srv, tool), tier in (tiers or {}).items():
        per[srv]["core"] += 1 if tier == "core" else 0
        if f"mcp__{srv}__{tool}" not in sc.tools:  # catalogued but never served: still a row
            rows.append(
                {
                    "server": srv,
                    "tool": tool,
                    "calls": 0,
                    "err": 0,
                    "last_call": None,
                    "last_served": None,
                    "tier": tier,
                }
            )
    for name in dead_core:
        per[name.split("/", 1)[0]]["core_dead"] += 1
    rows.sort(key=lambda x: (x["server"], -x["calls"], x["tool"]))
    coverage = []
    for srv in set(per) | set(roster) | set(sc.load):
        ld = sc.load.get(srv) or {"sessions": 0, "lacked": 0}
        coverage.append(
            {
                "server": srv,
                "scopes": sorted(roster.get(srv, ())),
                **per[srv],
                "load_sessions": ld["sessions"],
                "load_lacked": ld["lacked"],
            }
        )
    coverage.sort(key=lambda c: (not c["scopes"], -c["calls"], c["server"]))
    by_calls = Counter({k: v["ok"] + v["err"] + v["unknown"] for k, v in sc.stats.items() if server_of(k)})
    by_server: Counter[str] = Counter()
    for k, v in by_calls.items():
        by_server[server_of(k) or ""] += v
    report: Json = {
        "servers": by_server.most_common(),
        "dead_servers": dead,
        "tool_window_days": tool_days,
        "catalog": catalog_status,
        "core_dead": dead_core,
        "server_coverage": coverage,
        "tools": rows,
    }
    return findings, report


def print_report(
    sc: Scan, report: Json, findings: list[str], *, days: int, per_tool: bool, out: Callable[[str], None]
) -> None:
    """The human table: top tools, server coverage, optionally every tool, then the findings."""
    out(f"window {days}d   {sc.sessions} session(s) with tool calls, {sc.files} transcript file(s)\n")
    out(f"{'TOOL':<42} {'CALLS':>8} {'ERRORS':>8} {'RATE':>7}  NOTE")
    for name, s in sorted(sc.stats.items(), key=lambda kv: -sum(kv[1].values()))[:20]:
        rated = s["ok"] + s["err"]
        rate = f"{100 * s['err'] / rated:.0f}%" if rated else "-"
        note = "exit-nonzero is often deliberate" if name in SHELL_TOOLS else ""
        note += (("  " if note else "") + f"{s['unknown']} no result") if s["unknown"] > 0 else ""
        out(f"{name[:42]:<42} {sum(s.values()):>8} {s['err']:>8} {rate:>7}  {note}")
    out(f"\nMCP servers, {report['tool_window_days']}d tool window (configured first):")
    for c in report["server_coverage"]:
        scopes = ("+".join(c["scopes"]) or "-")[:16]
        out(
            f"  {c['server'][:30]:<30} {scopes:<16} {c['called']}/{c['served']:<6} {c['calls']:>8} "
            f"{c['last_call'] or '-':>11}"
        )
    if per_tool:
        for r in report["tools"]:
            out(
                f"    {r['server']}/{r['tool']:<44} {r['calls']:>7} {r['err']:>6} {r['last_call'] or 'never':>11} "
                f"{r['tier'] or ''}"
            )
    for x in findings:
        out("FINDING: " + x)


def add_arguments(p: argparse.ArgumentParser) -> None:
    """The `usage` subcommand's arguments."""
    p.add_argument("--projects", type=pathlib.Path, default=pathlib.Path.home() / ".claude" / "projects")
    p.add_argument("--claude-config", type=pathlib.Path, default=pathlib.Path.home() / ".claude.json")
    p.add_argument("--desktop-config", type=pathlib.Path, default=desktop_config(pathlib.Path.home()))
    p.add_argument(
        "--catalog", type=pathlib.Path, help="the catalog file (no catalog: the core-tool check says it did not run)"
    )
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--tool-days", type=int, default=90)
    p.add_argument("--per-tool", action="store_true")
    p.add_argument("--json", action="store_true", help="print findings and the report as JSON")


def main(a: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    """Run the meter. No transcripts, or no tool call in the window, is UNKNOWN (exit 2), never clean."""
    if not a.projects.is_dir():
        print(f"usage: {a.projects} not found -- usage UNKNOWN, not clean", file=sys.stderr)
        return EXIT_BLIND
    sc = scan(a.projects, a.days, a.tool_days)
    if not sc.stats:
        print(f"usage: no tool calls in {a.days}d across {sc.files} file(s) -- UNKNOWN", file=sys.stderr)
        return EXIT_BLIND
    roster, cfg_status, cfg_errors = read_configs(a.claude_config, a.desktop_config)
    tiers: Tiers | None = None
    aliases: dict[str, list[str]] = {}
    status = "absent"
    if a.catalog is not None:
        try:
            tiers, aliases = catalog_tiers(load_catalog(a.catalog))
            status = f"ok ({len(tiers)} tool(s), {sum(v == 'core' for v in tiers.values())} core)"
        except Blind as exc:
            status = f"error: {str(exc)[:60]}"
    findings, report = assess(
        sc, roster, cfg_errors, tiers, status, days=a.days, tool_days=a.tool_days, aliases=aliases
    )
    if a.json:
        head: Json = {"window_days": a.days, "sessions": sc.sessions, "files": sc.files, "configs": cfg_status}
        tail: Json = {"hook_blocks": sc.blocked.most_common(10), "shapes": sc.shapes.most_common(40)}
        out(json.dumps({**head, "findings": findings, **tail, **report}, indent=1))
    else:
        print_report(sc, report, findings, days=a.days, per_tool=a.per_tool, out=out)
    return EXIT_FINDINGS if findings else EXIT_CLEAN
