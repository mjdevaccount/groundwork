"""The ONE text of the Windmill v2 job queries, for readers that must use SQL instead of the API.

A sweep check, an exporter, a Grafana panel and a verify contract all ask the same few questions
of Windmill's database ("what failed in 24h", "what is each runnable's latest run"). Written by
hand at each site they drift apart: a dashboard joined schedules on `schedule.path` (the
SCHEDULE's own path) where the runnable is `schedule.script_path`, and lost every schedule whose
path differs from its flow's. Every query here is rendered from one place instead.

Each query renders to ONE line that starts with its own tag, e.g.

    /* pk-sql:failures managed_re=%5Ex window_h=24 */ SELECT ...

(tag values percent-encoded, so a regex with spaces survives). A consumer that can call Python
(a shell sweep) prints the query at run time. A consumer that cannot (a Grafana dashboard JSON,
an exporter's queries.yaml, a verify contract) vendors the rendered line in a JSON or YAML file
and proves it with `check`, naming the KEY whose values the consumer runs (`rawSql`, `query`):

- the file is PARSED, and only values under that key may carry a `pk-sql:` marker; a marker
  anywhere else (another field, a comment, a key) is drift, so a tagged copy in a field the
  consumer never runs cannot stand in for the one it does;
- each tagged value must be exactly one well-formed tag, at its start, then what that tag renders
  to (SQL whitespace and one trailing `;` aside), compared as the consumer reads it: a YAML block,
  a re-wrapped scalar and a JSON escape decode first, and any line added is drift;
- the caller pins how many tagged values there are (`--expect`) AND how many untagged values sit
  under the same key (`--expect-untagged`), so a deleted tag is drift, and so is an edited copy
  beside a tagged one the consumer no longer runs (a Grafana target duplicated, the original
  hidden, the copy rewritten: its tag is gone, the untagged count rises);
- the key is matched exactly; a case variant of it (`RawSQL` for `rawSql`) is refused, since
  YAML readers ignore it and Go's encoding/json fills the field from it;
- untagged values are counted as each format's reader yields them: JSON counts string values,
  YAML any scalar, so one document in the two formats may pin different untagged counts;
- what is NOT guarded: a consumer's own switch that stops a tagged value running (Grafana's
  `hide: true` on a target) is the consumer's to check; the untagged pin catches an edited copy
  added beside it, not one swapped for an untagged value already counted;
- what readers of the same file can disagree on is refused, not judged: YAML anchors, aliases,
  explicit tags, merge keys, several documents, non-string keys, YAML 1.1-only line breaks; keys
  equal once case-folded (Go's encoding/json matches keys that way), in JSON and YAML.

Raw text files are not read: a copy there has no parser to say where the query ends. A Grafana
panel interpolates `$name`, `${name}` and `[[name]]` in rawSql before it runs, so `render` refuses
a parameter holding any of them (a bare `$` regex anchor stays allowed), and one holding the
`pk-sql:` marker itself (its copy could never check clean).

    python -m platform_kit.windmill sql failures --param window_h=24 --param managed_re='...'
    python -m platform_kit.windmill sql-check --key rawSql --expect 3 --expect-untagged 9 dash.json

Tables: the v2 job tables (`v2_job` for what ran, `v2_job_completed` for how it ended), joined on
id; never the v1 `completed_job`/`queue` (gone) and never the `v2_as_*` compat views. A "run" is
a top-level flow or script job: Windmill's dependency/lock jobs share the flow's runnable_path
and end `success`, and a flow's steps are child jobs, so both are left out by kind and parent.
Server floor: the `singlestepflow` job kind (Windmill migration
`20251002151319_rename_singlescriptflow_to_singlestepflow`); on an older server every query
that names it fails on the enum. Checked live against Windmill CE 1.890.

Parameters are inputs, never consumer knowledge: the workspace, the window, and the regex that
marks a consumer's deliberate "managed" failures (result text) are all the caller's. String
values are quoted for `standard_conforming_strings = on` (the Postgres default since 9.1):
only `'` is doubled, so a server with it off must not run these queries.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote

if TYPE_CHECKING:
    from collections.abc import Callable

TAG = "pk-sql"

#: a top-level flow or script run (not a step, not a dependency/lock job). `singlestepflow` is a
#: script schedule with retry/recovery set: Windmill runs it as a one-step flow.
RUN = "j.kind IN ('flow','script','singlestepflow') AND j.parent_job IS NULL"
JOIN = "FROM v2_job_completed c JOIN v2_job j ON j.id = c.id"

_TAG_RE = re.compile(r"/\* " + TAG + r":(\w+)((?: \w+=[^ */]*)*) \*/")
MARK = TAG + ":"
#: what Grafana's SQL datasources interpolate before a query runs (`$__interval`, `${v}`, `[[v]]`);
#: a bare `$` before `)`, `'` or the end (a regex anchor) is left alone
_INTERPOLATED = re.compile(r"\$\w|\$\{|\[\[")
FORMATS = ("json", "yaml")


class SqlError(ValueError):
    """An unknown query, or a parameter it does not take or cannot accept."""


def lit(value: str) -> str:
    """A SQL string literal (standard_conforming_strings: only `'` needs doubling)."""
    if "\x00" in value:
        raise SqlError("a NUL byte cannot be in a SQL literal")
    return "'" + value.replace("'", "''") + "'"


def _hours(v: Any) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise SqlError(f"window_h must be a whole number of hours, got {v!r}") from None
    if not 0 < n <= 24 * 400:
        raise SqlError(f"window_h must be 1..{24 * 400}, got {n}")
    return n


def _ws(workspace: str | None) -> str:
    return f" AND j.workspace_id = {lit(workspace)}" if workspace else ""


def _managed(managed: str, managed_re: str | None, col: str = "c.result::text") -> str:
    if managed == "all":
        return ""
    if managed not in ("exclude", "only"):
        raise SqlError(f"managed must be exclude|only|all, got {managed!r}")
    if not managed_re:
        raise SqlError(f"managed={managed} needs managed_re (the result regex of a managed failure)")
    test = f"{col} ~ {lit(managed_re)}"
    return f" AND NOT ({test})" if managed == "exclude" else f" AND {test}"


def failures(
    window_h: Any = 24,
    *,
    managed: str = "exclude",
    managed_re: str | None = None,
    by: str = "count",
    limit: Any = 6,
    workspace: str | None = None,
) -> str:
    """Failed top-level runs that completed in the last `window_h` hours.

    `by=count` is one number; `by=path` is `(runnable_path, n)` rows, most first, `limit` of them.
    A count and its breakdown share this ONE predicate, so they cannot disagree."""
    where = (
        f"WHERE {RUN} AND c.status = 'failure' AND c.completed_at > now() - interval "
        f"'{_hours(window_h)} hours'{_managed(managed, managed_re)}{_ws(workspace)}"
    )
    if by not in ("count", "path"):
        raise SqlError(f"by must be count|path, got {by!r}")
    try:
        n = int(limit)
    except (TypeError, ValueError):
        raise SqlError(f"limit must be a whole number, got {limit!r}") from None
    if n < 1:
        raise SqlError(f"limit must be >= 1, got {n}")
    if by == "count":
        return f"SELECT count(*) {JOIN} {where}"
    path = "COALESCE(NULLIF(btrim(j.runnable_path),''),'(no runnable_path)')"
    return f"SELECT {path}, count(*) {JOIN} {where} GROUP BY 1 ORDER BY 2 DESC LIMIT {n}"


def _latest(workspace: str | None) -> str:
    return (
        f"SELECT DISTINCT ON (j.workspace_id, j.runnable_path) j.runnable_path AS path, "
        f"c.status::text AS status, c.completed_at, c.duration_ms, c.result::text AS res, "
        f"j.workspace_id AS ws {JOIN} WHERE {RUN} "
        f"AND j.runnable_path IS NOT NULL AND btrim(j.runnable_path) <> ''{_ws(workspace)} "
        f"ORDER BY j.workspace_id, j.runnable_path, c.completed_at DESC"
    )


def latest(workspace: str | None = None) -> str:
    """Each runnable's newest finished top-level run, per workspace:
    `(path, status, completed_at, duration_ms, res, ws)`."""
    return _latest(workspace)


def schedules_last_run(workspace: str | None = None) -> str:
    """Every schedule with its runnable's newest run, joined on `schedule.script_path` (the
    runnable), never `schedule.path` (the schedule's own name):
    `(path, script_path, enabled, cron, tz, completed_at, status, duration_ms)`."""
    sw = f" WHERE s.workspace_id = {lit(workspace)}" if workspace else ""
    return (
        f"WITH latest AS ({_latest(workspace)}) SELECT s.path, s.script_path, s.enabled, "
        f"s.schedule AS cron, s.timezone AS tz, l.completed_at, l.status, l.duration_ms "
        f"FROM schedule s LEFT JOIN latest l ON l.ws = s.workspace_id AND l.path = s.script_path{sw} "
        f"ORDER BY s.enabled DESC, s.path"
    )


def stale_failures(managed_re: str | None = None, managed: str = "exclude", workspace: str | None = None) -> str:
    """Runnables whose LATEST run failed and that still have an enabled schedule, at any age:
    `(path, completed_at)`, oldest first. A 24h failure window cannot see a weekly flow that
    broke and then stopped running; this can."""
    m = _managed(managed, managed_re, col="l.res")
    sw = f" AND s.workspace_id = {lit(workspace)}" if workspace else ""
    return (
        f"WITH latest AS ({_latest(workspace)}) SELECT l.path, l.completed_at FROM latest l "
        f"WHERE l.status = 'failure'{m} AND EXISTS (SELECT 1 FROM schedule s "
        f"WHERE s.workspace_id = l.ws AND s.script_path = l.path AND s.enabled{sw}) ORDER BY l.completed_at"
    )


def schedule_enabled(paths: str, workspace: str | None = None) -> str:
    """`(path, enabled)` for the comma-separated schedule `paths`; a path with no schedule is
    simply absent, so a caller compares the row count with what it asked for."""
    want = [p.strip() for p in str(paths).split(",") if p.strip()]
    if not want:
        raise SqlError("paths names no schedule")
    sw = f" AND workspace_id = {lit(workspace)}" if workspace else ""
    return f"SELECT path, enabled FROM schedule WHERE path IN ({', '.join(lit(p) for p in want)}){sw} ORDER BY path"


QUERIES: dict[str, Callable[..., str]] = {
    "failures": failures,
    "latest": latest,
    "schedules_last_run": schedules_last_run,
    "stale_failures": stale_failures,
    "schedule_enabled": schedule_enabled,
}


def render(name: str, **params: Any) -> str:
    """The tagged one-line text of query `name` with `params` (all values as strings; a `None`
    value is the parameter's default, so it is left out of the call and the tag)."""
    fn = QUERIES.get(name)
    if fn is None:
        raise SqlError(f"no query {name!r}; shipped: {', '.join(sorted(QUERIES))}")
    params = {k: v for k, v in params.items() if v is not None}
    for k, v in params.items():
        if not re.fullmatch(r"\w+", k):
            raise SqlError(f"parameter name {k!r} is not a word")
        if not str(v) or "\n" in str(v) or "\r" in str(v):
            raise SqlError(f"{k}={v!r}: a value must be non-empty and one line")
        if MARK in str(v):
            raise SqlError(f"{k}={v!r}: a value cannot hold the {MARK} marker (its copy could never check)")
        if _INTERPOLATED.search(str(v)):
            raise SqlError(f"{k}={v!r}: Grafana would interpolate this ($name, ${{name}}, [[name]]) before it runs")
    try:
        body = fn(**params)
    except TypeError as exc:
        raise SqlError(f"{name}: {exc}") from None
    try:
        tag = " ".join([f"{TAG}:{name}", *(f"{k}={quote(str(params[k]), safe='')}" for k in sorted(params))])
    except UnicodeEncodeError as exc:
        raise SqlError(f"{name}: a parameter that is not encodable text ({exc.reason})") from None
    return f"/* {tag} */ {body}"


def parse_params(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        k, sep, v = pair.partition("=")
        if not sep:
            raise SqlError(f"--param {pair!r} is not KEY=VALUE")
        out[k] = v
    return out


#: SQL whitespace (Postgres' lexer): str.strip() would also drop NBSP, NEL, U+2028 and friends,
#: which Postgres reads as part of the query
SQL_SPACE = " \t\r\n\f"
_SCALARS = (str, int, float, bool, type(None))
#: deepest JSON nesting checked; a fixed bound, so the verdict never rests on the
#: interpreter's stack (CPython 3.14 parses far deeper than 3.13 on a large stack)
MAX_DEPTH = 256


def _seen(keys: list[str]) -> None:
    folded: set[str] = set()
    for k in keys:
        if k.casefold() in folded:  # Go's encoding/json matches keys case-insensitively, last wins
            raise SqlError(f"duplicate key {k!r} (keys are compared case-folded)")
        folded.add(k.casefold())


def is_key(k: str, key: str) -> bool:
    """Whether mapping key `k` is the consumer's `key`. A case variant (`RawSQL` for `rawSql`) is
    refused: YAML readers and Grafana's panel path read only the exact key, Go's encoding/json fills
    it from any case, so readers disagree on whether that value runs."""
    if k != key and k.casefold() == key.casefold():
        raise SqlError(f"key {k!r} is a case variant of {key!r}: readers disagree on whether it runs")
    return k == key


def _no_dup(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    _seen([k for k, _ in pairs])
    return dict(pairs)


#: `(under the consumer's key, text)` for every string in a document
Strings = list[tuple[bool, str]]


def _json_strings(text: str, key: str) -> Strings:
    import json

    try:
        doc = json.loads(text, object_pairs_hook=_no_dup)
    except RecursionError:
        raise SqlError("JSON nested too deep to check") from None
    except SqlError:
        raise
    except ValueError as exc:
        raise SqlError(f"not valid JSON: {exc}") from None
    out: Strings = []
    stack: list[tuple[Any, bool, int]] = [(doc, False, 0)]
    while stack:
        node, under, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise SqlError(f"JSON nested too deep to check (over {MAX_DEPTH} levels)")
        if isinstance(node, str):
            out.append((under, node))
        elif isinstance(node, dict):
            for k, v in node.items():
                stack += [(k, False, depth + 1), (v, is_key(k, key) and isinstance(v, str), depth + 1)]
        elif isinstance(node, list):
            stack += [(v, False, depth + 1) for v in node]
        elif not isinstance(node, _SCALARS):  # pragma: no cover - json.loads builds only these
            raise SqlError(f"a {type(node).__name__} value: not a plain JSON document")
    return out


def _strings(text: str, fmt: str, key: str) -> Strings:
    if fmt == "json":
        return _json_strings(text, key)
    if fmt == "yaml":
        from .sql_yaml import yaml_strings  # the [windmill] extra (pyyaml); JSON needs none

        return yaml_strings(text, key)
    raise SqlError(f"format must be {'|'.join(FORMATS)}, got {fmt!r}")


def check(text: str, fmt: str, key: str) -> tuple[int, int, list[str]]:
    """`(tagged values, untagged values, problems)` for a JSON or YAML document (`fmt`) whose
    `key` values (matched exactly) are what the consumer runs. Only those values may carry a
    `pk-sql:` marker; each that does must
    be exactly one well-formed tag, at its start, then what that tag renders to (SQL whitespace
    and one trailing `;` aside). A marker anywhere else is a problem, and so is a file whose
    written markers and decoded markers do not number the same (one spelled with an escape).
    Both counts are the caller's to pin: zero tagged is blind, a deleted tag only shows as a
    lower tagged count, and an edited copy beside a tagged one the consumer stopped running (a
    hidden Grafana target) only as a higher untagged count. A document this cannot read exactly
    as its consumer would raises `SqlError`."""
    if not re.fullmatch(r"\w+", key or ""):
        raise SqlError(f"key must be a field name, got {key!r}")
    found, untagged, decoded, problems = 0, 0, 0, []
    for under, value in _strings(text, fmt, key):
        n = value.count(MARK)
        decoded += n
        if not n:
            untagged += under
            continue
        body = value.strip(SQL_SPACE)
        if not under:
            problems.append(f"{body[:70]!r}: a {MARK} marker outside a {key!r} value (the field the consumer runs)")
            continue
        found += 1
        if body.endswith(";"):
            body = body[:-1].rstrip(SQL_SPACE)
        m = _TAG_RE.match(body)
        if n > 1 or m is None:
            problems.append(f"{body[:70]!r}: a value must hold exactly one well-formed tag, at its start")
            continue
        try:
            want = render(m.group(1), **{k: unquote(v) for k, v in parse_params(m.group(2).split()).items()})
        except SqlError as exc:
            problems.append(f"{m.group(0)}: {exc}")
            continue
        if body != want:
            problems.append(f"{m.group(0)}: the value is not what this tag renders to")
    written = text.count(MARK)
    if written != decoded:  # a marker in a comment, or one spelled with an escape
        problems.append(f"{written} {MARK} marker(s) written in the file, {decoded} in its values")
    return found, untagged, problems
