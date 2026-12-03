"""The ToolSearch meter: how often Claude Code's deferred-tool search finds the tool the session uses.

`toolsearch_scan` classifies every search in the transcripts; this module counts them. Keyword
searches and `select:` loads are counted apart: a keyword search is a retrieval (did it find the
tool?), a `select:` load names its tools (were they there, and were they used?).

* `hit_rate`  = `called` / rated searches; `miss_rate` = (`zero` + `miss`) / rated. A rate with
  nothing to rate is None (unknown), never 0. `unknown` and `error` outcomes are not rated.
* per server: how often its tools were SURFACED by a search, CALLED after one, MISSED (the tool a
  keyword search did not find), and loaded but UNUSED.
* per query term (keyword searches): searches, called, missed, unused -- the words that miss.
* `missed_queries`: the keyword queries that missed most, each with the tool the session wanted.
* `select.not_found`: names a `select:` asked for that the search did not return.

`judge` makes findings only against thresholds the caller sets (none by default): the meter
reports, the consumer decides what is bad. A scan that could not read every due transcript says
so (`complete: false`), and unreadable transcripts are a finding: unknown, not clean.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from mcp_catalog.toolsearch_scan import scan_searches
from mcp_catalog.usage_scan import canonical_tool, server_of

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Callable

    from mcp_catalog.catalog import Json
    from mcp_catalog.toolsearch_scan import Event

#: The outcomes a rate is computed over.
RATED = ("called", "unused", "miss", "zero")
OUTCOMES = (*RATED, "unknown", "error")
#: How many rows each ranked list keeps.
TOP = 10
#: A rate is judged only over at least this many rated searches.
MIN_RATED = 20
#: The server key of a deferred tool that is not an MCP tool.
BUILTIN = "(built-in)"


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 3) if d else None


def _server(tool: str) -> str:
    return server_of(tool) or BUILTIN


def _norm(query: str) -> str:
    return " ".join(query.lower().split())[:80]


def terms(query: str) -> list[str]:
    """A keyword query's terms: lower-case alphanumeric runs of two characters or more, each once."""
    return list(dict.fromkeys(t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 1))


def requested(query: str) -> list[str]:
    """The canonical tool names a `select:a,b` query asks for."""
    body = query.split(":", 1)[1] if ":" in query else ""
    return [canonical_tool(n.strip()) for n in body.split(",") if n.strip()]


def _kind(evs: list[Event]) -> Json:
    out = Counter(str(e["outcome"]) for e in evs)
    rated = sum(out[o] for o in RATED)
    return {
        "searches": len(evs),
        "outcomes": {o: out[o] for o in OUTCOMES},
        "rated": rated,
        "hit_rate": _rate(out["called"], rated),
        "miss_rate": _rate(out["zero"] + out["miss"], rated),
        "re_searches": sum(1 for e in evs if e.get("research")),
    }


def _servers(events: list[Event]) -> list[Json]:
    per: defaultdict[str, dict[str, int]] = defaultdict(lambda: {"surfaced": 0, "called": 0, "missed": 0, "unused": 0})
    for e in events:
        matched = set(e.get("matched") or [])
        for n in matched:
            per[_server(n)]["surfaced"] += 1
        if e["outcome"] == "called" and e.get("used"):
            per[_server(str(e["used"]))]["called"] += 1
        if e["outcome"] == "unused":
            for s in {_server(n) for n in matched}:
                per[s]["unused"] += 1
        if e.get("wanted"):
            per[_server(str(e["wanted"]))]["missed"] += 1
    rows: list[Json] = [{"server": s, **v} for s, v in per.items()]
    return sorted(rows, key=lambda r: (-r["missed"], -r["unused"], -r["surfaced"], r["server"]))


def _terms(keyword: list[Event]) -> list[Json]:
    per: defaultdict[str, dict[str, int]] = defaultdict(lambda: {"searches": 0, "called": 0, "missed": 0, "unused": 0})
    for e in keyword:
        if e["outcome"] not in RATED:
            continue
        for t in terms(str(e["query"])):
            row = per[t]
            row["searches"] += 1
            key = "missed" if e["outcome"] in ("zero", "miss") else str(e["outcome"])
            row[key] += 1
    rows: list[Json] = [{"term": t, **v} for t, v in per.items() if v["missed"]]
    return sorted(rows, key=lambda r: (-r["missed"], -r["searches"], r["term"]))[:TOP]


def _missed_queries(keyword: list[Event]) -> list[Json]:
    n: Counter[str] = Counter()
    wanted: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for e in keyword:
        if e["outcome"] in ("zero", "miss"):
            q = _norm(str(e["query"]))
            n[q] += 1
            if e.get("wanted"):
                wanted[q][str(e["wanted"])] += 1
    return [
        {"query": q, "n": c, "wanted": wanted[q].most_common(1)[0][0] if wanted[q] else None}
        for q, c in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]
    ]


def summarize(events: list[Event]) -> Json:
    """The counts above from a list of `toolsearch_scan` events."""
    keyword = [e for e in events if e["kind"] == "keyword"]
    select = [e for e in events if e["kind"] == "select"]
    not_found: Counter[str] = Counter()
    for e in select:
        if e["outcome"] in RATED:
            got = set(e.get("matched") or [])
            not_found.update(n for n in requested(str(e["query"])) if n not in got)
    return {
        "searches": len(events),
        "keyword": _kind(keyword),
        "select": {**_kind(select), "not_found": not_found.most_common(TOP)},
        "servers": _servers(events),
        "terms": _terms(keyword),
        "missed_queries": _missed_queries(keyword),
        "newest": max((str(e["ts"]) for e in events), default=None),
    }


def measure(
    projects: pathlib.Path,
    days: int,
    *,
    now: float | None = None,
    cache_path: pathlib.Path | None = None,
    budget_s: float | None = None,
) -> Json:
    """Scan (incrementally, within `budget_s`) and summarize; the report says how much it read."""
    sc = scan_searches(projects, days, now=now, cache_path=cache_path, budget_s=budget_s)
    return {
        "window_days": days,
        **summarize(sc.events),
        "files": sc.files,
        "read": sc.read,
        "cached": sc.cached,
        "pending": sc.pending,
        "unreadable": sc.unreadable,
        "complete": sc.pending == 0 and sc.unreadable == 0,
        "elapsed_s": sc.elapsed_s,
        "cache": sc.cache,
    }


def _pct(r: Any) -> str:
    return f"{100 * r:.0f}%" if isinstance(r, (int, float)) else "n/a"


def judge(
    rep: Json,
    *,
    miss_rate_max: float | None = None,
    unused_rate_max: float | None = None,
    min_rated: int = MIN_RATED,
) -> list[str]:
    """Findings: unreadable transcripts, and each rate over its threshold (None = not judged)."""
    out: list[str] = []
    if rep.get("unreadable"):
        out.append(f"{rep['unreadable']} transcript(s) unreadable -- their ToolSearch outcomes UNKNOWN, not clean")
    kw, sel = rep["keyword"], rep["select"]
    if miss_rate_max is not None and kw["rated"] >= min_rated and (kw["miss_rate"] or 0) > miss_rate_max:
        top = rep["missed_queries"][0]["query"] if rep["missed_queries"] else "?"
        out.append(
            f"ToolSearch keyword searches missed {_pct(kw['miss_rate'])} of {kw['rated']} in "
            f"{rep['window_days']}d (top missed: {top!r}) -- improve that tool's description"
        )
    unused = _rate(sel["outcomes"]["unused"], sel["rated"])
    if unused_rate_max is not None and sel["rated"] >= min_rated and (unused or 0) > unused_rate_max:
        out.append(
            f"ToolSearch select: loads unused {_pct(unused)} of {sel['rated']} in {rep['window_days']}d "
            "-- tools loaded and never called"
        )
    return out


def print_report(rep: Json, out: Callable[[str], None]) -> None:
    """The human lines: both kinds, the servers with a miss or an unused load, the missed queries."""
    state = "complete" if rep["complete"] else f"PARTIAL ({rep['pending']} pending, {rep['unreadable']} unreadable)"
    out(
        f"\nToolSearch, {rep['window_days']}d: {rep['searches']} search(es) over {rep['files']} file(s) "
        f"({rep['read']} read, {rep['cached']} cached, {rep['elapsed_s']}s) -- {state}"
    )
    for kind in ("keyword", "select"):
        k = rep[kind]
        o = k["outcomes"]
        out(
            f"  {kind:<8} {k['searches']:>6}  hit {_pct(k['hit_rate']):>4}  miss {_pct(k['miss_rate']):>4}  "
            f"called {o['called']} unused {o['unused']} miss {o['miss']} zero {o['zero']} "
            f"re-search {k['re_searches']}"
        )
    for name, n in rep["select"]["not_found"]:
        out(f"  select not found: {name} x{n}")
    for r in [r for r in rep["servers"] if r["missed"] or r["unused"]][:TOP]:
        out(f"  {r['server'][:30]:<30} surfaced {r['surfaced']:>5} called {r['called']:>5} "
            f"missed {r['missed']:>4} unused {r['unused']:>4}")  # fmt: skip
    for q in rep["missed_queries"]:
        out(f"  missed x{q['n']}: {q['query']!r} -> wanted {q['wanted'] or '?'}")
