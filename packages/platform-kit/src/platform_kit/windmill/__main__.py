"""`python -m platform_kit.windmill`: the shipped templates, and the engine reads for a shell caller.

    list                                     the shipped template names
    copy NAME ROOT SCRIPT_PATH [--check]     write a template into a tree (exit 1 = drift under --check)
    version   ENGINE                         the server's version
    schedules ENGINE                         every live schedule, one JSON object per line
    schedule  ENGINE PATH                    one schedule as declared, its args read (JSON)
    runnables ENGINE                         every deployed flow and script, one JSON object per line
    runnable  ENGINE PATH (--flow|--script)  one deployed flow or script, its inputs read (JSON)
    runs      ENGINE (--since ISO|--hours H) [--schedule PATH] [--runnable PATH] [--all-levels]
                                             finished executions, newest start first, one per line
    result    ENGINE RUN_ID                  a finished run's stored result (JSON)
    silent    ENGINE [--grace-min 30] [--prom PREFIX] [--allow-empty]
                                             enabled schedules with no queued firing, or an overdue one
    drift     ENGINE --tree DIR [--include PREFIX]...
                                             the tree's schedules vs the live ones   ([windmill] extra)
    sql       NAME [--param KEY=VALUE]...    one shared v2 job query, a tagged line (`windmill.sql`)
    sql-check --key K --expect N --expect-untagged M FILE...
                                             every tagged K value in FILE (.json/.yaml) is what it renders
                                             to; N tagged and M untagged K values in all
    push-plan PLAN_JSON [--tree DIR]         a `wmill sync push --dry-run --json-output` plan: its
                                             total, or with --tree one row per change / live-only item
                                             (`change TYPE PATH`, `file PATH`, `flow|script|schedule|
                                             trigger PATH`; `push_plan`)
    diff-signs                               `--show-diffs` output on stdin, colour turned into + / -

ENGINE is `--base-url URL --workspace NAME` and the token, from `--token-env NAME` (the variable
the caller chose) or `--token-stdin` (one line). The token never goes on argv.

Exit: 0 clean · 1 findings · 2 blind (the engine could not be read, the token is missing, the tree
is absent, empty or unreadable, a push plan is not the CLI's result object, `silent` found no
schedule at all without `--allow-empty`, the extra is not installed, or the CLI itself crashed).
Blind prints nothing on stdout, so a textfile
written from `silent --prom` is never replaced by a verdict nobody read; the checked-timestamp
series going stale is what an outside rule sees. Exit 1 is only ever a verdict: a crash is 2.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..jobs import EngineBlind, LiveSchedule, Run, Runnable, ScheduleSpec
from ..jobs.judge import drift, prom_lines, silent
from . import copy, names, push_plan, sql
from .client import WindmillEngine

#: the longest overdue grace `silent` accepts: a week, in minutes
MAX_GRACE_MIN = 7 * 24 * 60


def _engine_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--base-url", required=True, help="the server's base URL (the API is <URL>/api)")
    p.add_argument("--workspace", required=True)
    tok = p.add_mutually_exclusive_group(required=True)
    tok.add_argument("--token-env", metavar="NAME", help="read the token from this environment variable")
    tok.add_argument("--token-stdin", action="store_true", help="read the token from the first line of stdin")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m platform_kit.windmill")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="the shipped template names")
    c = sub.add_parser("copy", help="write a template into a Windmill tree")
    c.add_argument("name")
    c.add_argument("root", help="the Windmill tree root (the directory holding u/, f/)")
    c.add_argument("script_path", help="the Windmill script path, e.g. u/admin/post_admin_run")
    c.add_argument("--check", action="store_true", help="write nothing; exit 1 if the tree's copy differs")
    _engine_args(sub.add_parser("version", help="the server's version"))
    _engine_args(sub.add_parser("schedules", help="every live schedule, one JSON object per line"))
    one = sub.add_parser("schedule", help="one schedule as declared, its args read")
    _engine_args(one)
    one.add_argument("path")
    _engine_args(sub.add_parser("runnables", help="every deployed flow and script, one JSON object per line"))
    r1 = sub.add_parser("runnable", help="one deployed flow or script, its inputs read")
    _engine_args(r1)
    r1.add_argument("path")
    kind = r1.add_mutually_exclusive_group(required=True)
    kind.add_argument("--flow", dest="is_flow", action="store_true")
    kind.add_argument("--script", dest="is_flow", action="store_false")
    rs = sub.add_parser("runs", help="finished executions, newest start first, one JSON object per line")
    _engine_args(rs)
    window = rs.add_mutually_exclusive_group(required=True)
    window.add_argument("--since", metavar="ISO", help="runs started after this instant (with a timezone)")
    window.add_argument("--hours", type=float, metavar="H", help="runs started in the last H hours")
    rs.add_argument("--schedule", metavar="PATH", help="only the runs this schedule fired")
    rs.add_argument("--runnable", metavar="PATH", help="only the runs of this flow or script")
    rs.add_argument("--all-levels", action="store_true", help="include the steps of a flow (default: top level)")
    res = sub.add_parser("result", help="a finished run's stored result")
    _engine_args(res)
    res.add_argument("run_id")
    s = sub.add_parser("silent", help="enabled schedules the engine is not going to fire")
    _engine_args(s)
    s.add_argument("--grace-min", type=float, default=30.0, help="minutes a queued firing may be overdue")
    s.add_argument("--prom", metavar="PREFIX", help="print a Prometheus textfile with this metric prefix")
    s.add_argument("--allow-empty", action="store_true", help="a workspace with no schedule is clean (default: blind)")
    d = sub.add_parser("drift", help="the tree's schedules vs the live ones")
    _engine_args(d)
    d.add_argument("--tree", required=True, help="the sync tree root (the directory holding u/, f/)")
    d.add_argument("--include", action="append", default=[], metavar="PREFIX", help="compare only these paths")
    q = sub.add_parser("sql", help="print one shared job query as a tagged line (no engine needed)")
    q.add_argument("name", help=f"one of: {', '.join(sorted(sql.QUERIES))}")
    q.add_argument("--param", action="append", default=[], metavar="KEY=VALUE")
    qc = sub.add_parser("sql-check", help="every tagged query in these files is what it renders to")
    qc.add_argument("files", nargs="+", help=".json, .yaml or .yml files")
    qc.add_argument("--key", required=True, help="the field whose values the consumer runs: rawSql, query")
    qc.add_argument("--expect", type=int, required=True, help="the number of tagged queries the files hold together")
    qc.add_argument(
        "--expect-untagged",
        type=int,
        required=True,
        help="the number of untagged values under --key the files hold together (an edited copy raises it)",
    )
    _push_plan_args(sub)
    return ap


def _push_plan_args(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pp = sub.add_parser("push-plan", help="a sync push dry-run plan: its total, or item by item")
    pp.add_argument("plan", help="the file `wmill sync push --dry-run --json-output` wrote")
    pp.add_argument("--tree", metavar="DIR", help="the Windmill tree the plan was made from: print one row per item")
    sub.add_parser("diff-signs", help="`sync push --dry-run --show-diffs` on stdin, its colour turned into + / -")


def _diff_signs() -> int:
    """`diff-signs`: stdin read whole first, so an undecodable byte midway is blind (2) with nothing
    printed, then each line with its colour turned into a sign."""
    try:
        text = sys.stdin.read()
    except (OSError, UnicodeDecodeError) as e:
        print(f"platform_kit.windmill: BLIND stdin: {e}", file=sys.stderr)
        return 2
    lines = text.split("\n")  # "\n" only, as a line-by-line read splits; a "\r" stays in its line
    if lines[-1] == "":  # str.split always returns at least one element
        lines.pop()
    for line in push_plan.diff_signs(lines):
        print(line)
    return 0


def _push_plan(a: argparse.Namespace) -> int:
    """`push-plan`: the plan's total, or with --tree its rows. A plan that is not the CLI's result
    object, or a tree that is not a directory or cannot be listed, is BLIND (2): a deleted file
    classified against a tree nobody could read would read as a live-only item to archive."""
    if a.cmd == "diff-signs":
        return _diff_signs()
    try:
        plan = push_plan.parse(json.loads(Path(a.plan).read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, ValueError) as e:  # PlanUnreadable and JSONDecodeError are ValueError
        print(f"platform_kit.windmill: BLIND {a.plan}: {e}", file=sys.stderr)
        return 2
    if a.tree is None:
        print(plan.total)
        return 0
    if not Path(a.tree).is_dir():
        print(f"platform_kit.windmill: BLIND {a.tree}: the tree is not a directory", file=sys.stderr)
        return 2
    try:  # classify fully before printing: a tree directory that could not be listed is blind
        rows = push_plan.classify(plan, Path(a.tree))
    except OSError as e:
        print(f"platform_kit.windmill: BLIND {a.tree}: {e}", file=sys.stderr)
        return 2
    for row in rows:
        print(" ".join(x for x in (row.kind, row.detail, row.path) if x))
    return 0


def _token(a: argparse.Namespace) -> str:
    if a.token_stdin:
        return sys.stdin.readline().strip()
    return os.environ.get(a.token_env, "")


def _schedule_json(s: LiveSchedule) -> str:
    spec = s.spec
    return json.dumps(
        {
            "path": spec.path,
            "runnable": spec.runnable,
            "is_flow": spec.is_flow,
            "cron": spec.cron,
            "timezone": spec.timezone,
            "enabled": spec.enabled,
            "args": None if spec.args is None else dict(spec.args),
            "next_at": s.next_at.isoformat() if s.next_at else None,
            "paused_until": s.paused_until.isoformat() if s.paused_until else None,
        },
        sort_keys=True,
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _spec_json(spec: ScheduleSpec) -> str:
    return json.dumps(
        {
            "path": spec.path,
            "runnable": spec.runnable,
            "is_flow": spec.is_flow,
            "cron": spec.cron,
            "timezone": spec.timezone,
            "enabled": spec.enabled,
            "args": None if spec.args is None else dict(spec.args),
        },
        sort_keys=True,
    )


def _runnable_json(r: Runnable) -> str:
    inputs = None if r.inputs is None else {k: dict(v) for k, v in r.inputs.items()}
    return json.dumps(
        {"path": r.path, "is_flow": r.is_flow, "edited_at": _iso(r.edited_at), "inputs": inputs}, sort_keys=True
    )


def _run_json(r: Run) -> str:
    return json.dumps(
        {
            "id": r.id,
            "state": r.state,
            "runnable": r.runnable,
            "schedule": r.schedule,
            "parent": r.parent,
            "created_at": _iso(r.created_at),
            "started_at": _iso(r.started_at),
            "ended_at": _iso(r.ended_at),
        },
        sort_keys=True,
    )


def _since(a: argparse.Namespace) -> datetime:
    if a.since is not None:
        return datetime.fromisoformat(a.since)  # a naive one is refused by runs(): ValueError, exit 2
    if not (math.isfinite(a.hours) and a.hours > 0):
        raise ValueError("--hours must be a positive number")
    return datetime.now(UTC) - timedelta(hours=a.hours)


def _reads(a: argparse.Namespace, engine: WindmillEngine) -> list[str]:
    """The plain reads: what to print, one line each."""
    if a.cmd == "version":
        return [engine.version()]
    if a.cmd == "schedule":
        return [_spec_json(engine.schedule(a.path))]
    if a.cmd == "runnables":
        return [_runnable_json(r) for r in engine.runnables()]
    if a.cmd == "runnable":
        return [_runnable_json(engine.runnable(a.path, is_flow=a.is_flow))]
    if a.cmd == "runs":
        got = engine.runs(since=_since(a), schedule=a.schedule, runnable=a.runnable, top_level=not a.all_levels)
        return [_run_json(r) for r in got]
    return [json.dumps(engine.result(a.run_id), sort_keys=True)]  # result


#: the verbs that print what the engine answered and judge nothing: exit 0 or blind 2
READS = frozenset({"version", "schedule", "runnables", "runnable", "runs", "result"})


def _templates(a: argparse.Namespace) -> int:
    if a.cmd == "list":
        print("\n".join(names()))
        return 0
    try:
        changed = copy(a.name, a.root, a.script_path, check=a.check)
    except (KeyError, ValueError) as e:
        print(f"platform_kit.windmill: {e}", file=sys.stderr)
        return 2
    for p in changed:
        print(f"{'DRIFT' if a.check else 'wrote'} {p}")
    return 1 if (a.check and changed) else 0


def _drift(a: argparse.Namespace, live: list[LiveSchedule]) -> int:
    try:
        from .tree import TreeError, read_tree
    except ImportError as e:
        print(f"platform_kit.windmill: drift needs the [windmill] extra ({e})", file=sys.stderr)
        return 2
    try:
        declared = read_tree(a.tree, include=a.include)
    except TreeError as e:
        print(f"platform_kit.windmill: {e}", file=sys.stderr)
        return 2
    prefixes = tuple(a.include)
    report = drift(declared, [s for s in live if not prefixes or s.path.startswith(prefixes)])
    lines = [f"MISSING {p}" for p in report.missing] + [f"EXTRA {p}" for p in report.extra]
    lines += [f"CHANGED {c.path} {c.field}: {c.declared!r} -> {c.live!r}" for c in report.changed]
    print("\n".join(lines or [f"clean: {len(declared)} schedules"]))
    return 0 if report.clean else 1


def _engine(a: argparse.Namespace) -> int:
    if a.cmd == "silent" and not (math.isfinite(a.grace_min) and 0 <= a.grace_min <= MAX_GRACE_MIN):
        raise ValueError(f"--grace-min must be a number of minutes from 0 to {MAX_GRACE_MIN}")
    token = _token(a)
    engine = WindmillEngine(a.base_url, a.workspace, token_source=lambda: token)
    if a.cmd in READS:
        lines = _reads(a, engine)
        if lines:
            print("\n".join(lines))
        return 0
    live = engine.schedules()
    if a.cmd == "schedules":
        print("\n".join(_schedule_json(s) for s in live))
        return 0
    if a.cmd == "drift":
        return _drift(a, live)
    if not live and not a.allow_empty:  # an empty workspace is an absence, like an empty tree
        print("platform_kit.windmill: BLIND empty: the workspace lists no schedule", file=sys.stderr)
        return 2
    now = datetime.now(UTC)
    quiet = silent(live, now, grace=timedelta(minutes=a.grace_min))
    if a.prom:
        print(prom_lines(live, quiet, now, prefix=a.prom), end="")
    else:
        enabled = sum(s.spec.enabled for s in live)
        lines = [f"SILENT {q.path} {q.reason}{f' {q.next_at.isoformat()}' if q.next_at else ''}" for q in quiet]
        print("\n".join(lines or [f"clean: {enabled} enabled schedules queued"]))
    return 1 if quiet else 0


def _sql(a: argparse.Namespace) -> int:
    if a.cmd == "sql":
        print(sql.render(a.name, **sql.parse_params(a.param)))
        return 0
    # read and check EVERY file before printing: a blind run prints nothing on stdout
    fmts = {".json": "json", ".yaml": "yaml", ".yml": "yaml"}
    problems: list[str] = []
    lines: list[str] = []
    total = others = 0
    for f in a.files:
        fmt = fmts.get(Path(f).suffix.lower())
        if fmt is None:  # a raw text file has no parser to say where a query ends
            print(f"platform_kit.windmill: BLIND {f}: sql-check reads .json, .yaml or .yml", file=sys.stderr)
            return 2
        try:
            text = Path(f).read_text(encoding="utf-8-sig")  # a BOM is an editor's, not the query's
            found, untagged, bad = sql.check(text, fmt, a.key)
        except (OSError, UnicodeDecodeError, sql.SqlError) as e:
            print(f"platform_kit.windmill: BLIND {f}: {e}", file=sys.stderr)
            return 2
        except ImportError as e:
            print(f"platform_kit.windmill: BLIND {f}: {e} (the [windmill] extra)", file=sys.stderr)
            return 2
        if not found:  # a file named to carry queries that carries none: nothing was checked
            print(f"platform_kit.windmill: BLIND {f}: no pk-sql tag", file=sys.stderr)
            return 2
        total += found
        others += untagged
        problems += [f"{f}: {p}" for p in bad]
        lines.append(f"{f}: {found} tagged quer{'y' if found == 1 else 'ies'}, {untagged} untagged, {len(bad)} drifted")
    if total != a.expect:  # a copy whose tag was deleted drops out of the count
        problems.append(f"expected {a.expect} tagged queries, found {total}")
    if others != a.expect_untagged:  # an edited copy beside a tagged one the consumer stopped running
        problems.append(f"expected {a.expect_untagged} untagged {a.key} values, found {others}")
    print("\n".join([*lines, *(problems or ["clean"])]))
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    try:
        if a.cmd in ("sql", "sql-check"):
            return _sql(a)
        if a.cmd in ("push-plan", "diff-signs"):
            return _push_plan(a)
        return _templates(a) if a.cmd in ("list", "copy") else _engine(a)
    except EngineBlind as e:
        print(f"platform_kit.windmill: BLIND {e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"platform_kit.windmill: {e}", file=sys.stderr)
        return 2
    except Exception:  # a crash did not finish looking: blind (2), never findings (1)
        print("platform_kit.windmill: BLIND crashed", file=sys.stderr)
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
