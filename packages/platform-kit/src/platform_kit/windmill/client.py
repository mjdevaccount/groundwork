"""`WindmillEngine`: the job-engine port (`platform_kit.jobs.Engine`) over Windmill's REST API.

Stdlib only (`urllib`), so it runs from a bare source checkout under `python -S -P`, the way a
shell library calls a platform-kit CLI. Windmill's own Python client (`wmill`) was the candidate to
wrap; it is not used because it needs httpx (absent from a bare interpreter), its methods are
untyped, a failed request raises a bare `Exception` (an auth refusal and an outage look the same),
and a falsy token silently falls back to process environment variables. Every read here is a GET;
the value is in the classification, not the transport.

    engine = WindmillEngine("http://127.0.0.1:8000", "demo", token_source=lambda: read_token())
    engine.schedules()        # schedules/list + the queued scheduled firings, merged by schedule path
    engine.schedule(path)     # schedules/get/{path}: one schedule, its args read
    engine.runnables()        # flows/list + scripts/list: every deployed flow and script
    engine.runnable(path, is_flow=True)  # flows/get/{path} or scripts/get/p/{path}: inputs read
    engine.runs(since=t)      # jobs/completed/list, started after t, newest first, one row per id
    engine.result(id)         # jobs_u/completed/get_result/{id}
    engine.version()          # /api/version
    engine.variable(path)     # variables/get_value/{path}: Windmill's own, not part of the port

The token comes from `token_source` on EVERY request (a rotated token is picked up without a
restart) and never appears in an error. Every failure is `EngineBlind`: unreachable, `auth`
(401/403, or an empty token), `not_found` (404), `http` (any other non-2xx, after `retries` on
429/502/503/504; a redirect is never followed, so a 3xx lands here and the token never reaches
another host), `bad_response` (not the documented shape, or not HTTP at all), `truncated` (a
listing that filled one `WHOLE`-row answer: narrow the window). Query names and row shapes are
Windmill's (server 1.890, conformance-read against its source).

Every listing is read in ONE request of `WHOLE` rows, never paged: each is ordered by a column that
moves while it is read (`edited_at`, `created_at`) and has no tiebreak, so offset paging can skip a
row that moved or tied across a page boundary. A listing too big for one answer is `truncated`.

What the server does not say is unknown, never assumed: the schedule listing (`ScheduleLight`)
carries neither `args` nor `paused_until`. `args` stays `None` (unknown). `paused_until` is read
from `schedules/get/{path}` for the schedules where it can change a verdict -- enabled, with no
queued firing or one due at read time -- and is `None` (not read) elsewhere.

Give the reader a workspace-wide token. A token scoped by schedule path gets a listing without the
schedules outside its scope (server 1.890 filters it), so they are never judged and `silent()`
reads clean over a partial set (`drift` still reports them MISSING). A token scoped by tag or job
path sees the whole listing but only its own queue rows, so out-of-scope schedules read as having
no firing. A token whose role cannot write code gets a `scripts/list` of plain scripts only (server
1.890 narrows the kinds), so `runnables()` under it omits trigger, approval and failure scripts.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from urllib.parse import quote, urlencode, urlsplit

from ..jobs import EngineBlind, LiveSchedule, Run, Runnable, RunState, ScheduleSpec, exact_path

__all__ = ["NOT_EXECUTIONS", "RETRY_STATUSES", "WHOLE", "Transport", "WindmillEngine", "urllib_transport"]

#: statuses a new attempt can clear: rate limited, or a proxy in front of a restarting server
RETRY_STATUSES = frozenset({429, 502, 503, 504})

#: the most rows one Windmill listing answers (`MAX_PER_PAGE`, server 1.890 utils.rs)
WHOLE = 10_000

#: the job kinds Windmill files under a runnable's path without running it: a lockfile resolution
#: (fired on deploy), an editor preview, a deploy hook (`JobKind`, server 1.890 windmill-types).
#: `runs()` asks the server to leave them out, so a new execution kind is still counted.
NOT_EXECUTIONS = ("preview", "flowpreview", "dependencies", "flowdependencies", "appdependencies", "deploymentcallback")

#: (url, headers, timeout_s) -> (status, body). Raises OSError when there is no answer at all,
#: `http.client.HTTPException` when the answer is not HTTP.
Transport = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is answered, never followed: urllib would resend `Authorization` to wherever it
    points (another host, or https -> http), and a login page's 200 would read as an answer."""

    def redirect_request(self, *_args: object, **_kw: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
    """The default transport: one GET through `urllib`; a non-2xx answer (a 3xx included) is
    returned, not raised, and no redirect is followed."""
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            return int(resp.status), bytes(resp.read())
    except urllib.error.HTTPError as e:
        with e:
            return int(e.code), bytes(e.read())


def _when(raw: object, name: str) -> datetime | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise EngineBlind("bad_response", f"{name} is not a timestamp string")
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as e:
        raise EngineBlind("bad_response", f"{name} {raw!r} is not ISO-8601") from e
    if value.utcoffset() is None:
        raise EngineBlind("bad_response", f"{name} {raw!r} has no timezone")
    return value


def _str(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise EngineBlind("bad_response", f"{key} is missing or not a string")
    return value


def _bool(row: Mapping[str, object], key: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        raise EngineBlind("bad_response", f"{key} is missing or not a boolean")
    return value


def _opt_str(row: Mapping[str, object], key: str) -> str | None:
    value = row.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise EngineBlind("bad_response", f"{key} is not a string")
    return value


def _rows(payload: object, what: str) -> list[Mapping[str, object]]:
    if not isinstance(payload, list) or not all(isinstance(r, dict) for r in payload):
        raise EngineBlind("bad_response", f"{what} is not a list of objects")
    return cast("list[Mapping[str, object]]", payload)


def _object(payload: object, what: str) -> Mapping[str, object]:
    if not isinstance(payload, dict):
        raise EngineBlind("bad_response", f"{what} is not an object")
    return cast("Mapping[str, object]", payload)


def _spec(row: Mapping[str, object]) -> ScheduleSpec:
    args = row.get("args")
    if args is not None and not isinstance(args, dict):
        raise EngineBlind("bad_response", "args is not an object")
    return ScheduleSpec(
        path=_str(row, "path"),
        runnable=_str(row, "script_path"),
        is_flow=_bool(row, "is_flow"),
        cron=_str(row, "schedule"),
        timezone=_str(row, "timezone"),
        enabled=_bool(row, "enabled"),
        args=cast("dict[str, object] | None", args),
    )


def _inputs(row: Mapping[str, object]) -> dict[str, Mapping[str, object]] | None:
    """The input schema's `properties` (None: the engine stored no schema; `{}`: it declares none)."""
    schema = row.get("schema")
    if schema is None:
        return None
    props = _object(schema, "schema").get("properties", {})
    if not isinstance(props, dict) or not all(isinstance(v, dict) for v in props.values()):
        raise EngineBlind("bad_response", "schema.properties is not an object of objects")
    return cast("dict[str, Mapping[str, object]]", props)


def _state(row: Mapping[str, object]) -> RunState:
    if row.get("canceled") is True:
        return "canceled"
    if row.get("is_skipped") is True:
        return "skipped"
    return "success" if _bool(row, "success") else "failure"


class WindmillEngine:
    """The four `Engine` reads against one Windmill workspace. See the module docstring."""

    def __init__(
        self,
        base_url: str,
        workspace: str,
        *,
        token_source: Callable[[], str],
        timeout_s: float = 15.0,
        retries: int = 2,
        backoff_s: float = 0.5,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"base_url {base_url!r} must be an http(s) URL with a host")
        if not workspace:
            raise ValueError("workspace must be named")
        if retries < 0 or timeout_s <= 0:
            raise ValueError("retries must be >= 0 and timeout_s > 0")
        self._api = base_url.rstrip("/") + "/api"
        self._ws = f"{self._api}/w/{quote(workspace, safe='')}"
        self._token_source = token_source
        self._timeout_s = timeout_s
        self._retries = retries
        self._backoff_s = backoff_s
        self._transport = transport
        self._sleep = sleep
        self._clock = clock

    # -- transport -------------------------------------------------------------------------------
    def _get(self, url: str) -> bytes:
        token = self._token_source()
        if not token:
            raise EngineBlind("auth", "the token source returned an empty token")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        for attempt in range(self._retries + 1):
            try:
                status, body = self._transport(url, headers, self._timeout_s)
            except OSError as e:  # URLError, a refused connection and a timeout are all OSError
                raise EngineBlind("unreachable", type(e).__name__) from e
            except http.client.HTTPException as e:  # a bad status line, a body cut short
                raise EngineBlind("bad_response", type(e).__name__) from e
            if 200 <= status < 300:
                return body
            if status in RETRY_STATUSES and attempt < self._retries:
                self._sleep(self._backoff_s * 2**attempt)
                continue
            if status in (401, 403):
                raise EngineBlind("auth", status=status)
            raise EngineBlind("not_found" if status == 404 else "http", status=status)
        raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises

    def _json(self, url: str) -> object:
        body = self._get(url)
        try:
            return cast("object", json.loads(body))
        except ValueError as e:
            raise EngineBlind("bad_response", "the answer is not JSON") from e

    def _whole(self, path: str, params: Mapping[str, str]) -> list[Mapping[str, object]]:
        query = urlencode({**params, "page": "1", "per_page": str(WHOLE)})
        rows = _rows(self._json(f"{self._ws}/{path}?{query}"), path)
        if len(rows) >= WHOLE:
            raise EngineBlind("truncated", f"{path} filled one {WHOLE}-row answer")
        return rows

    def _schedule_row(self, path: str) -> Mapping[str, object]:
        if not path:
            raise ValueError("path must be named")
        return _object(self._json(f"{self._ws}/schedules/get/{quote(path, safe='/')}"), f"schedule {path}")

    def _paused_until(self, path: str) -> datetime | None:
        return _when(self._schedule_row(path).get("paused_until"), "paused_until")

    # -- the port --------------------------------------------------------------------------------
    def schedules(self) -> list[LiveSchedule]:
        """Every schedule in the workspace, with the earliest queued top-level firing of each.

        A queue row carries no `parent_job` (server 1.890), and a flow's steps carry the flow's
        `schedule_path`, so top level is asked of the server (`has_null_parent`) and a row marked
        `is_flow_step` is still skipped. A row with `started_at` set is a running flow put back in
        the queue between steps, still holding its original `scheduled_for`: not a next firing.

        The listing carries no `args` (measured: 0 of 160 on server 1.890): unknown (`None`), which
        `drift()` does not compare. `paused_until` is read per schedule only where it can change a
        verdict (enabled, no queued firing or one due at read time); elsewhere it is `None`, not read.
        """
        firings: dict[str, datetime] = {}
        queued = self._whole(
            "jobs/queue/list", {"running": "false", "trigger_kind": "schedule", "has_null_parent": "true"}
        )
        for job in queued:
            path = _opt_str(job, "schedule_path")
            at = _when(job.get("scheduled_for"), "scheduled_for")
            if path is None or at is None or job.get("is_flow_step") is True or job.get("started_at") is not None:
                continue
            if path not in firings or at < firings[path]:
                firings[path] = at
        out: dict[str, LiveSchedule] = {}
        for row in self._whole("schedules/list", {}):
            spec = _spec(row)
            live = LiveSchedule(spec, firings.get(spec.path))
            if out.setdefault(spec.path, live) != live:
                raise EngineBlind("bad_response", f"schedule {spec.path} is listed twice, differently")
        now = self._clock()
        for path, live in out.items():
            if live.spec.enabled and (live.next_at is None or live.next_at <= now):
                out[path] = LiveSchedule(live.spec, live.next_at, self._paused_until(path))
        return list(out.values())

    def schedule(self, path: str) -> ScheduleSpec:
        """One schedule as declared, its `args` read (`schedules/get/{path}`). The full row always
        carries `args` (server 1.890 `Schedule`); a null there is no args, so `{}`."""
        spec = _spec(self._schedule_row(path))
        return spec if spec.args is not None else replace(spec, args={})

    def runnables(self) -> list[Runnable]:
        """Every deployed flow and script, by path. The server's listings leave out an archived
        runnable, one with only a draft, and a script with no callable main (server 1.890
        `list_flows`, `list_scripts`); neither carries a schema, so `inputs` is `None` (not read)."""
        out: dict[tuple[str, bool], Runnable] = {}
        for is_flow, route, stamp in ((True, "flows/list", "edited_at"), (False, "scripts/list", "created_at")):
            for row in self._whole(route, {}):
                r = Runnable(_str(row, "path"), is_flow, _when(row.get(stamp), stamp))
                if out.setdefault((r.path, is_flow), r) != r:
                    raise EngineBlind("bad_response", f"{route} lists {r.path} twice, differently")
        return sorted(out.values(), key=lambda r: (r.path, not r.is_flow))

    def runnable(self, path: str, *, is_flow: bool) -> Runnable:
        """One deployed flow (`flows/get/{path}`) or script (`scripts/get/p/{path}`), its `inputs`
        read. An archived one, or a library script (no main; `scripts/list` leaves it out, server 1.890
        `auto_kind = 'lib'`), is `not_found`: it is not what a schedule can fire."""
        if not path:
            raise ValueError("path must be named")
        route, stamp = ("flows/get", "edited_at") if is_flow else ("scripts/get/p", "created_at")
        row = _object(self._json(f"{self._ws}/{route}/{quote(path, safe='/')}"), f"{route} {path}")
        if row.get("archived") is True or row.get("auto_kind") == "lib":
            raise EngineBlind("not_found", f"{path} is archived or is a library with no main")
        return Runnable(_str(row, "path"), is_flow, _when(row.get(stamp), stamp), _inputs(row))

    def runs(
        self,
        *,
        since: datetime,
        schedule: str | None = None,
        runnable: str | None = None,
        top_level: bool = True,
    ) -> list[Run]:
        """Finished executions that started after `since`, newest START first, one per id.

        The server's `order_desc` is not by start time (measured: 646 runs on server 1.890 came back
        out of start order), so the order is set here. The kinds in `NOT_EXECUTIONS` are left out
        by the server (`job_kinds`, negated). A window holding `WHOLE` runs or more is `truncated`:
        ask for a later `since`. `schedule` and `runnable` are ONE exact path each: the server reads
        `script_path_exact` as a `,`-split list with `!` negating (server 1.890 jobs types.rs).
        """
        if since.utcoffset() is None:
            raise ValueError("since must carry a timezone")
        exact_path("schedule", schedule)
        exact_path("runnable", runnable)
        params = {
            "started_after": since.isoformat(),
            "order_desc": "true",
            "job_kinds": ",".join(f"!{k}" for k in NOT_EXECUTIONS),
        }
        if schedule is not None:
            params["schedule_path"] = schedule
        if runnable is not None:
            params["script_path_exact"] = runnable
        if top_level:
            params["has_null_parent"] = "true"
        out: dict[str, Run] = {}
        for row in self._whole("jobs/completed/list", params):
            created = _when(row.get("created_at"), "created_at")
            if created is None:
                raise EngineBlind("bad_response", "created_at is missing")
            run_id = _str(row, "id")
            out.setdefault(
                run_id,
                Run(
                    id=run_id,
                    runnable=_opt_str(row, "script_path"),
                    state=_state(row),
                    created_at=created,
                    schedule=_opt_str(row, "schedule_path"),
                    parent=_opt_str(row, "parent_job"),
                    started_at=_when(row.get("started_at"), "started_at"),
                    ended_at=_when(row.get("completed_at"), "completed_at"),
                ),
            )
        return sorted(out.values(), key=lambda r: r.started_at or r.created_at, reverse=True)

    def result(self, run_id: str) -> object:
        """A finished run's stored result (`jobs_u/completed/get_result/{id}`)."""
        if not run_id:
            raise ValueError("run_id must be named")
        return self._json(f"{self._ws}/jobs_u/completed/get_result/{quote(run_id, safe='')}")

    def version(self) -> str:
        """The server's version string (`/api/version`, plain text)."""
        try:
            return self._get(f"{self._api}/version").decode("utf-8").strip()
        except UnicodeDecodeError as e:
            raise EngineBlind("bad_response", "the version is not UTF-8") from e

    # -- Windmill's own, not the port ------------------------------------------------------------
    def variable(self, path: str) -> str:
        """A workspace variable's value (`variables/get_value/{path}`, a JSON string); the server
        decrypts a secret one for a token allowed to read it. An error names the path, never the
        value."""
        if not path:
            raise ValueError("path must be named")
        value = self._json(f"{self._ws}/variables/get_value/{quote(path, safe='/')}")
        if not isinstance(value, str):
            raise EngineBlind("bad_response", f"variable {path} is not a string")
        return value
