"""What each deferred-tool search in a Claude Code transcript led to: was the tool the session used found?

Claude Code loads a deferred tool through its built-in `ToolSearch` tool: a `select:a,b` query loads
named tools, any other query is a keyword search. The result lists the matches as `tool_reference`
blocks, and a search that matches nothing still returns success -- so a failure rate cannot see a
retrieval miss. Each search is classified from what the SAME transcript does afterwards:

* `zero`    -- it matched nothing;
* `miss`    -- a keyword search matched something, but the first deferred tool the session called
  next in the same turn is one it did not match and that was not loaded before it (`wanted` names
  it). A `select:` load names the tools it wants, so it is `called`, `unused` or `zero`, never a miss;
* `called`  -- otherwise, a matched tool is called later in the transcript (`used` names the first);
* `unused`  -- it matched something and nothing above happened;
* `unknown` / `error` -- no result in the file, or the result is an error (left out of every rate).

A `select:` event records `not_found`: the names it asked for that the result did not return,
computed from the FULL query and match list before either is capped for storage (a query cut at
QUERY_CAP ends mid-name, and a name past MATCH_CAP is not missing -- counting either as not found
made up most of the column on live data, 2026-12-03).

A `zero` keyword search records `wanted` the same way. A search that is not `called` and is followed,
in the same turn, by another search before any deferred tool is called is a RE-SEARCH (`research`).

A "deferred tool" is one the transcript's `deferred_tools_delta` attachments served or a search in
the file matched; a tool loaded at session start (`mcp__` or not) is neither, so it is never
`wanted`. A turn ends at a user prompt (a `user` record that is not a tool result).

INCREMENTAL AND BOUNDED. A file's events depend on that file alone, so they are cached by (size,
mtime): an unchanged file is never read again. Files are read newest first until `budget_s` runs
out; the rest are counted as `pending`, and the next run continues from the cache. The window is
applied to the events' own timestamps when they are returned, so a cached entry never goes stale;
an entry for a file that left the window is dropped, so the cache stays the size of the window.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from typing import TYPE_CHECKING, Any, NamedTuple

from mcp_catalog.usage_scan import MARKERS, canonical_tool, iso, parse_records

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Callable, Iterable

#: The built-in tool that loads deferred tools.
SEARCH = "ToolSearch"
#: Bump when an event's meaning changes: a cache of another version is discarded, never read.
CACHE_VERSION = 2
#: A query is stored at most this long; a match list at most this many names.
QUERY_CAP = 200
MATCH_CAP = 25
#: A transcript line is decoded when it holds a marker of the usage scan or is a user record.
_MARKERS = (*MARKERS, b'"type":"user"', b'"type": "user"')

Event = dict[str, Any]


class SearchScan(NamedTuple):
    """The window's search events (one per search, deduplicated across files) and what was read.

    `files` were due (modified inside the window); `read` were parsed this run, `cached` came from the
    cache, `pending` were left for the next run by the budget, `unreadable` could not be opened.
    `cache` is None when the cache was read as found, else what happened to it (`none` when no
    cache path was given, `new`, `reset (...)`).
    """

    events: list[Event]
    files: int
    read: int
    cached: int
    pending: int
    unreadable: int
    elapsed_s: float
    cache: str | None


def _is_prompt(rec: dict[str, Any]) -> bool:
    if rec.get("type") != "user" or rec.get("isMeta"):
        return False
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    return bool(blocks) and not any(b.get("type") == "tool_result" for b in blocks)


def _matches(block: dict[str, Any], rec: dict[str, Any]) -> list[str]:
    content = block.get("content")
    names = [
        str(b["tool_name"])
        for b in (content if isinstance(content, list) else [])
        if isinstance(b, dict) and b.get("type") == "tool_reference" and b.get("tool_name")
    ]
    if not names:  # the session's own copy of the result carries the match list too
        extra = rec.get("toolUseResult")
        found = extra.get("matches") if isinstance(extra, dict) else None
        names = [str(n) for n in found] if isinstance(found, list) else []
    return list(dict.fromkeys(canonical_tool(n) for n in names))


def _is_error(block: dict[str, Any]) -> bool:
    # `is_error` is a bool from the API and the string "True" after a bridge round-trip
    return bool(block.get("is_error")) and str(block.get("is_error")).lower() != "false"


class _Call(NamedTuple):
    uid: str
    name: str
    ts: str
    turn: int
    query: str


def _calls(recs: Iterable[dict[str, Any]]) -> tuple[list[_Call], dict[str, tuple[bool, list[str]]], set[str]]:
    """(calls in file order, {search id: (error, matches)}, deferred tool names)."""
    calls: list[_Call] = []
    seen: set[str] = set()
    searches: set[str] = set()
    results: dict[str, tuple[bool, list[str]]] = {}
    deferred: set[str] = set()
    turn = 0
    for rec in recs:
        att = rec.get("attachment")
        if isinstance(att, dict) and att.get("type") == "deferred_tools_delta":
            deferred.update(canonical_tool(str(n)) for n in att.get("addedNames") or [])
            continue
        if _is_prompt(rec):
            turn += 1
            continue
        content = (rec.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and str(b.get("id")) not in seen:
                seen.add(str(b.get("id")))
                inp = b.get("input")
                query = str(inp.get("query") or "") if isinstance(inp, dict) else ""
                name = canonical_tool(str(b.get("name") or "?"))
                calls.append(_Call(str(b.get("id")), name, str(rec["timestamp"]), turn, query))
                if name == SEARCH:
                    searches.add(str(b.get("id")))
            elif b.get("type") == "tool_result":
                uid = str(b.get("tool_use_id"))
                if uid in searches and uid not in results:
                    results[uid] = (_is_error(b), _matches(b, rec))
    return calls, results, deferred


def requested(query: str) -> list[str]:
    """The canonical tool names a `select:a,b` query asks for."""
    body = query.split(":", 1)[1] if ":" in query else ""
    return [canonical_tool(n.strip()) for n in body.split(",") if n.strip()]


def classify(recs: Iterable[dict[str, Any]]) -> list[Event]:
    """One event per search call in one transcript's records (in file order); see the module docstring."""
    calls, results, deferred = _calls(recs)
    matched_any = {n for _, m in results.values() for n in m}
    deferred |= matched_any

    def is_deferred(name: str) -> bool:
        return name != SEARCH and name in deferred

    events: list[Event] = []
    loaded: set[str] = set()
    for i, c in enumerate(calls):
        if c.name != SEARCH:
            continue
        q = c.query.strip()
        kind = "select" if q.lower().startswith("select:") else "keyword"
        ev: Event = {"id": c.uid, "ts": c.ts, "query": q[:QUERY_CAP], "kind": kind, "matched": [], "not_found": [],
                     "outcome": "unknown", "used": None, "wanted": None, "research": False}  # fmt: skip
        events.append(ev)
        if c.uid not in results:
            continue
        err, matched = results[c.uid]
        ev["matched"] = matched[:MATCH_CAP]
        if kind == "select" and not err:
            got = set(matched)
            ev["not_found"] = [n for n in requested(q) if n not in got]
        if err:
            ev["outcome"] = "error"
            continue
        later = calls[i + 1 :]
        used = next((x.name for x in later if x.name in matched), None)
        same_turn = [x for x in later if x.turn == c.turn]
        # the turn's first deferred call that this search matched or that was not loaded before it
        nxt = next(
            (x.name for x in same_turn if is_deferred(x.name) and (x.name in matched or x.name not in loaded)), None
        )
        first = next((x for x in same_turn if x.name == SEARCH or is_deferred(x.name)), None)
        ev["used"] = used
        if kind == "keyword" and nxt is not None and nxt not in matched:
            ev["wanted"] = nxt
        if not matched:
            ev["outcome"] = "zero"
        elif ev["wanted"] is not None:
            ev["outcome"] = "miss"
        elif used is not None:
            ev["outcome"] = "called"
        else:
            ev["outcome"] = "unused"
        ev["research"] = ev["outcome"] != "called" and first is not None and first.name == SEARCH
        loaded.update(matched)
    return events


def read_file(path: pathlib.Path) -> list[Event]:
    """The search events of one transcript. Raises OSError when it cannot be read."""
    data = path.read_bytes()
    if SEARCH.encode() not in data:
        return []
    return classify(parse_records(data.splitlines(), _MARKERS))


def _load_cache(path: pathlib.Path | None) -> tuple[dict[str, Any], str | None]:
    if path is None:
        return {}, "none"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "new"
    except (OSError, ValueError) as exc:
        return {}, f"reset ({type(exc).__name__})"
    if not isinstance(doc, dict) or doc.get("version") != CACHE_VERSION or not isinstance(doc.get("files"), dict):
        return {}, "reset (another version)"
    return dict(doc["files"]), None


def _save_cache(path: pathlib.Path, files: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            json.dump({"version": CACHE_VERSION, "files": files}, fh, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def scan_searches(
    projects: pathlib.Path,
    days: int,
    *,
    now: float | None = None,
    cache_path: pathlib.Path | None = None,
    budget_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> SearchScan:
    """Every search in the last `days` days under `projects`, newest file first, within `budget_s`."""
    start = clock()
    now = time.time() if now is None else now
    cutoff_t, cutoff = now - days * 86400, iso(now - days * 86400)
    due: list[tuple[float, pathlib.Path, os.stat_result]] = []
    for path in projects.rglob("*.jsonl"):
        try:
            st = path.stat()
        except OSError:  # pragma: no cover - a file removed mid-walk
            continue
        if st.st_mtime >= cutoff_t:
            due.append((st.st_mtime, path, st))
    due.sort(key=lambda x: (-x[0], str(x[1])))
    old, note = _load_cache(cache_path)
    fresh: dict[str, Any] = {}
    read = cached = pending = unreadable = 0
    events: list[Event] = []
    seen: set[str] = set()
    for _, path, st in due:
        key = str(path)
        hit = old.get(key)
        if isinstance(hit, dict) and hit.get("size") == st.st_size and hit.get("mtime_ns") == st.st_mtime_ns:
            got: list[Event] = list(hit.get("events") or [])
            cached += 1
        elif budget_s is not None and clock() - start > budget_s:
            pending += 1
            continue
        else:
            try:
                got = read_file(path)
            except OSError:
                unreadable += 1
                continue
            read += 1
        fresh[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "events": got}
        for ev in got:  # a resumed session copies its history: the newest file owns a shared search
            if ev["id"] not in seen and str(ev["ts"]) >= cutoff:
                seen.add(ev["id"])
                events.append(ev)
    if cache_path is not None:
        _save_cache(cache_path, fresh)
    return SearchScan(events, len(due), read, cached, pending, unreadable, round(clock() - start, 1), note)
