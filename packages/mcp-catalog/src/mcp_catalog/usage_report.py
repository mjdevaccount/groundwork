"""How the usage meter's verdicts are shown: the human table and the JSON document.

Nothing here decides anything (`usage.assess` does); this only lays the scan, the report and the
findings out. Repeated shell shapes and hook blocks are a browsing aid, never findings: a list capped
and saturated by everyday commands would be present on every run, and a finding that is always
present is not a finding.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from mcp_catalog.usage_scan import SHELL_TOOLS, Scan

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp_catalog.catalog import Json

#: A shell shape run at least this often is shown as a tool that does not exist yet.
REPEAT_MIN = 25
#: Shell primitives: how a shell is used, never evidence that a command wants wrapping.
PRIMITIVE = frozenset(
    {
        "cd", "ls", "cat", "echo", "grep", "sed", "awk", "head", "tail", "wc", "find", "printf", "test",
        "true", "cp", "mv", "mkdir", "rm", "chmod", "sort", "uniq", "tr", "cut", "xargs", "which", "diff",
        "touch", "pwd", "date", "jq", "",
    }
)  # fmt: skip
#: What the status line adds when no catalog was given.
NO_CATALOG = "(core-tool check did not run)"


def repeats(sc: Scan) -> list[tuple[str, int]]:
    """Shell shapes run at least `REPEAT_MIN` times whose command is not a primitive (at most 15)."""
    return [
        (sh, n) for sh, n in sc.shapes.most_common(40) if n >= REPEAT_MIN and (sh.split() or [""])[0] not in PRIMITIVE
    ][:15]


def _total(s: dict[str, int]) -> int:
    return s["ok"] + s["err"] + s["unknown"]


def _tool_table(sc: Scan, out: Callable[[str], None]) -> None:
    out(f"{'TOOL':<42} {'CALLS':>8} {'ERRORS':>8} {'RATE':>7}  NOTE")
    for name, s in sorted(sc.stats.items(), key=lambda kv: -_total(kv[1]))[:20]:
        rated = s["ok"] + s["err"]
        rate = f"{100 * s['err'] / rated:.0f}%" if rated else "-"
        note = "exit-nonzero is often deliberate" if name in SHELL_TOOLS else ""
        if s["unknown"] > 0:
            note = (note + "  " if note else "") + f"{s['unknown']} no result"
        out(f"{name[:42]:<42} {_total(s):>8} {s['err']:>8} {rate:>7}  {note}")


def _coverage(report: Json, days: int, out: Callable[[str], None]) -> None:
    out(
        f"\nMCP servers, {report['tool_window_days']}d tool window (configured first; an uncalled tool is "
        "selection noise, an uncalled server a standing tax):"
    )
    out(f"  {'SERVER':<30} {'SCOPE':<16} {'CALLED/SERVED':>13} {'CALLS':>8} {'LAST CALL':>11}  NOTE")
    for c in report["server_coverage"]:
        note = []
        if c["server"] in report["dead_servers"]:
            note.append(f"CONFIGURED, NO CALLS IN {days}d")
        if c["load_lacked"]:
            note.append(f"did not load in {c['load_lacked']}/{c['load_sessions']} session(s)")
        if c["core_dead"]:
            note.append(f"{c['core_dead']} core tool(s) never called")
        scopes = ("+".join(c["scopes"]) or "-")[:16]
        called = f"{c['called']}/{c['served']}"
        last = c["last_call"] or "-"
        out(f"  {c['server'][:30]:<30} {scopes:<16} {called:>13} {c['calls']:>8} {last:>11}  {'; '.join(note)}")


def print_report(
    sc: Scan,
    report: Json,
    findings: list[str],
    cfg_status: dict[str, str],
    *,
    days: int,
    per_tool: bool,
    out: Callable[[str], None],
) -> None:
    """The human table: top tools, configs, server coverage, optionally every tool, then the findings."""
    out(f"window {days}d   {sc.sessions} session(s) with tool calls, {sc.files} transcript file(s)\n")
    _tool_table(sc, out)
    catalog = report["catalog"] + (f" {NO_CATALOG}" if report["catalog"] == "absent" else "")
    configs = ", ".join(f"{k} {v}" for k, v in cfg_status.items())
    out(f"\nconfigs: {configs}   catalog: {catalog}")
    _coverage(report, days, out)
    if per_tool:
        cur = None
        for r in report["tools"]:
            if r["server"] != cur:
                cur = r["server"]
                out(f"\n  {cur}")
            last, tier = r["last_call"] or "never", r["tier"] or ""
            out(f"    {r['tool'][:44]:<44} {r['calls']:>7} {r['err']:>6} {last:>11} {tier:>8}")
    shown = repeats(sc)
    if shown:
        out("\nRepeated shell shapes -- a command run this often is a tool that does not exist:")
        for sh, n in shown:
            out(f"  {sh:<40} {n:>5}")
    if sc.blocked:
        out("\nHook blocks (a guard nobody counts cannot be told from one that never fires):")
        for why, n in sc.blocked.most_common(10):
            out(f"  {why[:56]:<56} {n:>4}")
    for x in findings:
        out("FINDING: " + x)


def json_report(sc: Scan, report: Json, findings: list[str], cfg_status: dict[str, str], *, days: int) -> Json:
    """The JSON document: when, the window, the configs, the findings, the browsing aids, the report."""
    ranked = sorted(sc.stats.items(), key=lambda kv: -(kv[1]["ok"] + kv[1]["err"]))[:10]
    return {
        "checked_at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_days": days,
        "sessions": sc.sessions,
        "files": sc.files,
        "scan": {"read": sc.read, "cached": sc.cached, "cache": sc.cache},
        "calls": sum(_total(s) for s in sc.stats.values()),
        "findings": findings,
        "top": [{"tool": k, "calls": _total(v), "err": v["err"]} for k, v in ranked],
        "repeats": repeats(sc),
        "hook_blocks": sc.blocked.most_common(10),
        "shapes": sc.shapes.most_common(40),
        "configs": cfg_status,
        **report,
    }
