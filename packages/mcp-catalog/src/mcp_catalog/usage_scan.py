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

from mcp_catalog.transcript_cache import FileCache, due_files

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
#: Bump when what `extract` produces changes -- its events, or anything it calls (`command_shape`,
#: `canonical_tool`, `SHELL_TOOLS`, `_BLOCKED`): a cached extract is replayed, never recomputed, so an
#: unbumped change serves the old answer until each file changes. The cache also keys on `subcommands`.
#: `test_the_extract_is_pinned_to_the_cache_version` fails until both move together.
CACHE_VERSION = 1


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
    server: sessions that tried to load it and sessions that LACKED it. `read` and `cached` count
    the files read and the files replayed from the cache; `cache` is the cache's note (see
    `transcript_cache.FileCache`).
    """

    stats: dict[str, dict[str, int]]
    shapes: Counter[str]
    blocked: Counter[str]
    files: int
    sessions: int
    tools: dict[str, dict[str, Any]]
    load: dict[str, dict[str, Any]]
    read: int = 0
    cached: int = 0
    cache: str | None = None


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

    def delta(self, uuid: object, ts: str, sid: str, added: list[str], failed: dict[str, str]) -> None:
        if uuid is not None:
            if uuid in self.seen_att:
                return
            self.seen_att.add(uuid)
        if ts >= self.tool_iso:
            for n in added:
                self.tools[n]["last_served"] = max(self.tools[n]["last_served"] or "", ts)
        if ts >= self.cutoff:
            self.served[sid].update(s for s in map(server_of, added) if s)
            self.failed[sid].update(failed)

    def use(self, uid: object, ts: str, name: str, shape: str, pending: dict[object, tuple[str, bool, bool]]) -> bool:
        if uid is not None:
            if uid in self.counted:
                return False
            self.counted.add(uid)
        in_main, in_tool = ts >= self.cutoff, ts >= self.tool_iso and server_of(name) is not None
        if not (in_main or in_tool):
            return False
        pending[uid] = (name, in_main, in_tool)
        if in_tool:
            self.tools[name]["calls"] += 1
            self.tools[name]["last_call"] = max(self.tools[name]["last_call"] or "", ts)
        if in_main:
            self.stats[name]["unknown"] += 1
            if shape:
                self.shapes[shape] += 1
        return in_main

    def result(self, uid: object, err: bool, label: str | None, pending: dict[object, tuple[str, bool, bool]]) -> None:
        got = pending.pop(uid, None)
        if not got:
            return
        name, in_main, in_tool = got
        if in_tool and err:
            self.tools[name]["err"] += 1
        if not in_main:
            return
        self.stats[name]["unknown"] -= 1
        self.stats[name]["err" if err else "ok"] += 1
        if err and label is not None:
            self.blocked[label] += 1

    def replay(self, events: list[list[Any]]) -> bool:
        """Count one transcript's `extract`; True when it holds a tool call in the failure window (a session)."""
        used = False
        pending: dict[object, tuple[str, bool, bool]] = {}
        for ev in events:
            if ev[2] < self.horizon:
                continue
            if ev[0] == "d":
                self.delta(ev[1], ev[2], ev[3], ev[4], ev[5])
            elif ev[0] == "c":
                used = self.use(ev[1], ev[2], ev[3], ev[4], pending) or used
            else:
                self.result(ev[1], ev[3], ev[4], pending)
        return used


def _blocked_label(b: dict[str, Any]) -> str | None:
    """The hook label of a failed result that a PreToolUse hook refused, else None."""
    txt = b.get("content")
    if isinstance(txt, list):  # a string in older transcripts, a list of blocks in newer ones
        txt = " ".join(t for x in txt if isinstance(x, dict) and isinstance(t := x.get("text"), str))
    if not (isinstance(txt, str) and "PreToolUse" in txt):
        return None
    m = _BLOCKED.search(txt)
    return m.group(1).strip() if m else "unlabelled"


def extract(
    records: Iterable[dict[str, Any]], path: pathlib.Path, subcommands: frozenset[str] = SUBCOMMANDS
) -> list[list[Any]]:
    """A transcript's tool events in file order, window-free -- what `_Pass.replay` counts and the cache keeps.

    `["d", uuid, ts, session, served mcp tools, {server: error code}]` for a served-tools delta,
    `["c", id, ts, tool, shell shape or ""]` for a call, `["r", tool_use_id, ts, is_error, hook label]`
    for a result. Tool and server names are canonical; the shape depends on `subcommands`.
    """
    out: list[list[Any]] = []
    for rec in records:
        ts = str(rec["timestamp"])
        att = rec.get("attachment")
        if isinstance(att, dict) and att.get("type") == "deferred_tools_delta":
            added = [n for n in (canonical_tool(str(x)) for x in att.get("addedNames") or []) if server_of(n)]
            failed: dict[str, str] = {}
            for fl in att.get("failedMcpServers") or []:
                nm = fl.get("name") if isinstance(fl, dict) else fl
                if nm:
                    failed[canon_server(nm)] = str((fl.get("errorCode") if isinstance(fl, dict) else None) or "?")
            out.append(["d", rec.get("uuid"), ts, str(rec.get("sessionId") or path), added, failed])
            continue
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                name = canonical_tool(str(b.get("name") or "?"))
                inp = b.get("input")
                cmd = inp.get("command") if isinstance(inp, dict) and name in SHELL_TOOLS else None
                out.append(["c", b.get("id"), ts, name, command_shape(str(cmd), subcommands) if cmd else ""])
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                # `is_error` is a bool from the API and the string "True" after a bridge round-trip
                err = bool(b.get("is_error")) and str(b.get("is_error")).lower() != "false"
                out.append(["r", b.get("tool_use_id"), ts, err, _blocked_label(b) if err else None])
    return out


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


def _records(path: pathlib.Path) -> list[dict[str, Any]] | None:
    try:
        fh = path.open("rb")
    except OSError:
        return None
    with fh:
        return parse_records(fh)


def scan(
    projects: pathlib.Path,
    days: int,
    tool_days: int | None = None,
    now: float | None = None,
    subcommands: frozenset[str] = SUBCOMMANDS,
    *,
    cache_path: pathlib.Path | None = None,
) -> Scan:
    """Read every transcript under `projects` once, newest file first (see `command_shape` for `subcommands`).

    With `cache_path`, each file's `extract` is kept in a `transcript_cache.FileCache` and an
    unchanged file is replayed from it instead of read; the counts are the same either way.
    """
    now = time.time() if now is None else now
    tool_days = days if tool_days is None else tool_days
    p = _Pass(days, tool_days, now, subcommands)
    main_cutoff = now - days * 86400
    cache = FileCache(cache_path, [CACHE_VERSION, sorted(subcommands)])
    files = sessions = read = cached = 0
    for path, st in due_files(projects, now - max(days, tool_days) * 86400):
        files += 1 if st.st_mtime >= main_cutoff else 0
        events = cache.get(path, st)
        if events is not None:
            cached += 1
        else:
            recs = _records(path)
            events = [] if recs is None else extract(recs, path, subcommands)
            if recs is not None:  # an unreadable file is not cached: the next run tries it again
                read += 1
                cache.put(path, st, events)
        sessions += 1 if p.replay(events) else 0
    cache.save()
    load: defaultdict[str, dict[str, Any]] = defaultdict(lambda: {"sessions": 0, "lacked": 0, "codes": Counter()})
    for sid in set(p.served) | set(p.failed):
        served, failed = p.served.get(sid, set()), p.failed.get(sid, {})
        for srv in served | set(failed):
            load[srv]["sessions"] += 1
        for srv, code in failed.items():
            if srv not in served:
                load[srv]["lacked"] += 1
                load[srv]["codes"][code] += 1
    return Scan(
        dict(p.stats), p.shapes, p.blocked, files, sessions, dict(p.tools), dict(load), read, cached, cache.note
    )
