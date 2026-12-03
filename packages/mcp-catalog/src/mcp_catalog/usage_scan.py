"""One pass over Claude Code's transcripts (`~/.claude/projects/**/*.jsonl`): what was called, what failed.

Two windows in one read: the FAILURE window (`days`) counts every tool's calls and results, shell
command shapes and hook blocks; the TOOL window (`tool_days`, usually wider) counts each MCP tool's
calls and the last time a session was served it. Reads only; never writes to a transcript.

Rules the numbers depend on:

* A call is counted once across files, keyed by its `tool_use` id: a resumed session copies its
  history into a new file, and the newest file owns the shared calls.
* A record is in a window by its own timestamp, never its file's mtime (a long session's file is
  touched today and holds records from months ago); mtime only skips files wholly too old.
* `deferred_tools_delta` attachments say which tools a session was SERVED and which servers FAILED
  to connect; a server that failed and was served later in the same session did not go missing.
* A `tool_use` with no `tool_result` (a session killed mid-call) is counted but left out of the
  rate: an unknown outcome is not a success.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Iterable

#: Tools whose `is_error` means "exited nonzero" -- often deliberate, so never judged a failure.
SHELL_TOOLS = frozenset({"Bash", "PowerShell", "BashOutput", "KillShell"})
#: Shell keywords: control flow at the head of a command line, not the activity.
KEYWORDS = frozenset(
    {
        "for",
        "while",
        "until",
        "if",
        "case",
        "do",
        "done",
        "then",
        "fi",
        "esac",
        "{",
        "(",
        "[",
        "[[",
        "!",
        "time",
        "exec",
        "eval",
        "set",
        "export",
        "local",
    }
)
#: Commands whose verb (first argument) is the activity.
SUBCOMMANDS = frozenset({"git", "docker", "gh", "uv", "npm", "make", "systemctl", "kubectl"})
_CD = re.compile(r"""^\s*cd\s+(?:'[^']*'|"[^"]*"|\S+)\s*(?:&&|;|\n)\s*""")
_ENV = re.compile(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")
_BLOCKED = re.compile(r"BLOCKED: ([^\n]{0,70})")


def command_shape(cmd: str, subcommands: frozenset[str] = SUBCOMMANDS) -> str:
    """A shell invocation reduced to the thing that was RUN, for repeat counting.

    The leading `cd`, env assignments, control-flow keywords and arguments go; for a command in
    `subcommands` (and `python*`) the first non-option argument is kept as the verb. Only the
    first line is read: the rest of a heredoc invocation is its body.
    """
    c = _ENV.sub("", _CD.sub("", cmd or "")).strip()
    parts = c.split("\n", 1)[0].split() if c else []
    if not parts:
        return ""
    i = 0
    head = os.path.basename(parts[0].strip("'\"("))
    while head in KEYWORDS and i + 1 < len(parts):
        i += 1
        head = os.path.basename(parts[i].strip("'\"("))
    if head in KEYWORDS:
        return ""
    if head in subcommands or head.startswith("python"):
        for p in parts[i + 1 :]:
            if not p.startswith(("-", "<", ">", "|", "&")):
                return f"{head} {os.path.basename(p)}"
    return head


def canon_server(name: str) -> str:
    """One server, one key: lower-cased, `_` -> `-` (clients spell one server both ways)."""
    return str(name).replace("_", "-").lower()


def server_of(tool: str) -> str | None:
    """The canonical server of an `mcp__server__tool` name, else None."""
    if not tool.startswith("mcp__"):
        return None
    return canon_server(tool[5:].split("__", 1)[0])


def canonical_tool(tool: str) -> str:
    """One tool, one key: the server segment canonical, the tool name as written."""
    rest = tool[5:] if tool.startswith("mcp__") else ""
    if "__" not in rest:
        return tool
    srv, name = rest.split("__", 1)
    return f"mcp__{canon_server(srv)}__{name}"


def iso(t: float) -> str:
    """A UTC ISO-8601 second (`YYYY-MM-DDTHH:MM:SS`): compares correctly against a record's timestamp."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))


class Scan(NamedTuple):
    """One pass over the corpus.

    `stats`, `shapes`, `blocked`, `files`, `sessions` and `load` are the failure window; `tools`
    (per canonical MCP tool: calls, err, last_call, last_served) is the tool window. `load` is per
    server: sessions that tried to load it and sessions that LACKED it.
    """

    stats: dict[str, dict[str, int]]
    shapes: Counter[str]
    blocked: Counter[str]
    files: int
    sessions: int
    tools: dict[str, dict[str, Any]]
    load: dict[str, dict[str, Any]]


class _Pass:
    def __init__(self, days: int, tool_days: int, now: float, subcommands: frozenset[str]) -> None:
        self.subcommands = subcommands
        self.cutoff, self.tool_iso = iso(now - days * 86400), iso(now - tool_days * 86400)
        self.horizon = iso(now - max(days, tool_days) * 86400)
        self.stats: defaultdict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "err": 0, "unknown": 0})
        self.tools: defaultdict[str, dict[str, Any]] = defaultdict(
            lambda: {"calls": 0, "err": 0, "last_call": None, "last_served": None}
        )
        self.shapes: Counter[str] = Counter()
        self.blocked: Counter[str] = Counter()
        self.counted: set[object] = set()
        self.seen_att: set[object] = set()
        self.served: defaultdict[str, set[str]] = defaultdict(set)
        self.failed: defaultdict[str, dict[str, str]] = defaultdict(dict)

    def delta(self, rec: dict[str, Any], att: dict[str, Any], ts: str, sid: str) -> None:
        key = rec.get("uuid")
        if key is not None:
            if key in self.seen_att:
                return
            self.seen_att.add(key)
        added = [canonical_tool(str(n)) for n in att.get("addedNames") or []]
        if ts >= self.tool_iso:
            for n in (n for n in added if server_of(n)):
                self.tools[n]["last_served"] = max(self.tools[n]["last_served"] or "", ts)
        if ts >= self.cutoff:
            self.served[sid].update(s for s in map(server_of, added) if s)
            for fl in att.get("failedMcpServers") or []:
                nm = fl.get("name") if isinstance(fl, dict) else fl
                code = (fl.get("errorCode") if isinstance(fl, dict) else None) or "?"
                if nm:
                    self.failed[sid][canon_server(nm)] = str(code)

    def use(self, b: dict[str, Any], ts: str, pending: dict[object, tuple[str, bool, bool]]) -> bool:
        uid = b.get("id")
        if uid is not None:
            if uid in self.counted:
                return False
            self.counted.add(uid)
        name = canonical_tool(b.get("name") or "?")
        in_main, in_tool = ts >= self.cutoff, ts >= self.tool_iso and server_of(name) is not None
        if not (in_main or in_tool):
            return False
        pending[uid] = (name, in_main, in_tool)
        if in_tool:
            self.tools[name]["calls"] += 1
            self.tools[name]["last_call"] = max(self.tools[name]["last_call"] or "", ts)
        if in_main:
            self.stats[name]["unknown"] += 1
            if name in SHELL_TOOLS:
                sh = command_shape((b.get("input") or {}).get("command", ""), self.subcommands)
                if sh:
                    self.shapes[sh] += 1
        return in_main

    def result(self, b: dict[str, Any], pending: dict[object, tuple[str, bool, bool]]) -> None:
        got = pending.pop(b.get("tool_use_id"), None)
        if not got:
            return
        name, in_main, in_tool = got
        # `is_error` is a bool from the API and the string "True" after a bridge round-trip
        err = bool(b.get("is_error")) and str(b.get("is_error")).lower() != "false"
        if in_tool and err:
            self.tools[name]["err"] += 1
        if not in_main:
            return
        self.stats[name]["unknown"] -= 1
        self.stats[name]["err" if err else "ok"] += 1
        txt = b.get("content")
        if isinstance(txt, list):  # a string in older transcripts, a list of blocks in newer ones
            txt = " ".join(x.get("text", "") for x in txt if isinstance(x, dict))
        if err and isinstance(txt, str) and "PreToolUse" in txt:
            m = _BLOCKED.search(txt)
            self.blocked[m.group(1).strip() if m else "unlabelled"] += 1

    def read(self, path: pathlib.Path) -> bool:
        """Count one transcript; True when it holds a tool call in the failure window (a session)."""
        used = False
        pending: dict[object, tuple[str, bool, bool]] = {}
        for rec in _records(path):
            ts = str(rec["timestamp"])
            if ts < self.horizon:
                continue
            att = rec.get("attachment")
            if isinstance(att, dict) and att.get("type") == "deferred_tools_delta":
                self.delta(rec, att, ts, str(rec.get("sessionId") or path))
                continue
            content = (rec.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    used = self.use(b, ts, pending) or used
                elif isinstance(b, dict) and b.get("type") == "tool_result":
                    self.result(b, pending)
        return used


#: A transcript line is decoded only when it holds one of these (a tool call, its result, a served-tools delta).
MARKERS = (b'"tool_use"', b'"tool_result"', b'"deferred_tools_delta"')


def parse_records(lines: Iterable[bytes], markers: tuple[bytes, ...] = MARKERS) -> list[dict[str, Any]]:
    """The timestamped JSON records among `lines` that hold one of `markers`; a bad line is skipped."""
    out: list[dict[str, Any]] = []
    for line in lines:  # bytes: only a line that passes the substring filter is decoded
        if not any(m in line for m in markers):
            continue
        try:
            rec = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:  # a truncated tail is not a crash
            continue
        if isinstance(rec, dict) and rec.get("timestamp"):
            out.append(rec)
    return out


def _records(path: pathlib.Path) -> list[dict[str, Any]]:
    try:
        fh = path.open("rb")
    except OSError:
        return []
    with fh:
        return parse_records(fh)


def scan(
    projects: pathlib.Path,
    days: int,
    tool_days: int | None = None,
    now: float | None = None,
    subcommands: frozenset[str] = SUBCOMMANDS,
) -> Scan:
    """Read every transcript under `projects` once, newest file first (see `command_shape` for `subcommands`)."""
    now = time.time() if now is None else now
    tool_days = days if tool_days is None else tool_days
    p = _Pass(days, tool_days, now, subcommands)
    oldest, main_cutoff = now - max(days, tool_days) * 86400, now - days * 86400
    found = []
    for path in projects.rglob("*.jsonl"):
        try:
            mt = path.stat().st_mtime
        except OSError:  # pragma: no cover - a file removed mid-walk
            continue
        if mt >= oldest:
            found.append((mt, path))
    files = sessions = 0
    for mt, path in sorted(found, key=lambda x: (-x[0], str(x[1]))):
        files += 1 if mt >= main_cutoff else 0
        sessions += 1 if p.read(path) else 0
    load: defaultdict[str, dict[str, Any]] = defaultdict(lambda: {"sessions": 0, "lacked": 0, "codes": Counter()})
    for sid in set(p.served) | set(p.failed):
        served, failed = p.served.get(sid, set()), p.failed.get(sid, {})
        for srv in served | set(failed):
            load[srv]["sessions"] += 1
        for srv, code in failed.items():
            if srv not in served:
                load[srv]["lacked"] += 1
                load[srv]["codes"][code] += 1
    return Scan(dict(p.stats), p.shapes, p.blocked, files, sessions, dict(p.tools), dict(load))
