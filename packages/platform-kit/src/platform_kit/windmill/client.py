"""`WindmillEngine`: the job-engine port (`platform_kit.jobs.Engine`) over Windmill's REST API.

Stdlib only (`urllib`), so it runs from a bare source checkout under `python -S -P`, the way a
shell library calls a platform-kit CLI. Windmill's own Python client (`wmill`) was the candidate to
wrap; it is not used because it needs httpx (absent from a bare interpreter), its methods are
untyped, a failed request raises a bare `Exception` (an auth refusal and an outage look the same),
and a falsy token silently falls back to process environment variables. The four reads here are
four GETs; the value is in the classification, not the transport.

    engine = WindmillEngine("http://127.0.0.1:8000", "demo", token_source=lambda: read_token())
    engine.schedules()   # schedules/list + the queued scheduled firings, merged by schedule path
    engine.runs(since=t) # jobs/completed/list, started after t, newest first, paged
    engine.result(id)    # jobs_u/completed/get_result/{id}
    engine.version()     # /api/version

The token comes from `token_source` on EVERY request (a rotated token is picked up without a
restart) and never appears in an error. Every failure is `EngineBlind`: unreachable, `auth`
(401/403, or an empty token), `not_found` (404), `http` (any other non-2xx, after `retries` on
429/502/503/504), `bad_response` (not the documented shape), `truncated` (a listing that did not
end within `max_pages`). Query names are Windmill's OpenAPI (server 1.890).
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import cast
from urllib.parse import quote, urlencode, urlsplit

from ..jobs import EngineBlind, LiveSchedule, Run, RunState, ScheduleSpec

__all__ = ["RETRY_STATUSES", "Transport", "WindmillEngine", "urllib_transport"]

#: statuses a new attempt can clear: rate limited, or a proxy in front of a restarting server
RETRY_STATUSES = frozenset({429, 502, 503, 504})

#: (url, headers, timeout_s) -> (status, body). Raises OSError when there is no answer at all.
Transport = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]


def urllib_transport(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
    """The default transport: one GET through `urllib`, a non-2xx answer returned, not raised."""
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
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
        per_page: int = 100,
        max_pages: int = 100,
        retries: int = 2,
        backoff_s: float = 0.5,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"base_url {base_url!r} must be an http(s) URL with a host")
        if not workspace:
            raise ValueError("workspace must be named")
        if per_page < 1 or max_pages < 1 or retries < 0 or timeout_s <= 0:
            raise ValueError("per_page and max_pages must be >= 1, retries >= 0, timeout_s > 0")
        self._api = base_url.rstrip("/") + "/api"
        self._ws = f"{self._api}/w/{quote(workspace, safe='')}"
        self._token_source = token_source
        self._timeout_s = timeout_s
        self._per_page = per_page
        self._max_pages = max_pages
        self._retries = retries
        self._backoff_s = backoff_s
        self._transport = transport
        self._sleep = sleep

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

    def _paged(self, path: str, params: Mapping[str, str]) -> list[Mapping[str, object]]:
        out: list[Mapping[str, object]] = []
        for page in range(1, self._max_pages + 1):
            query = urlencode({**params, "page": str(page), "per_page": str(self._per_page)})
            rows = _rows(self._json(f"{self._ws}/{path}?{query}"), path)
            out += rows
            if len(rows) < self._per_page:
                return out
        raise EngineBlind("truncated", f"{path} did not end within {self._max_pages} pages")

    # -- the port --------------------------------------------------------------------------------
    def schedules(self) -> list[LiveSchedule]:
        """Every schedule in the workspace, with the earliest queued top-level firing of each.

        The listing's `args` is absent (measured: 0 of 160 on server 1.890); absent or null reads
        as unknown (`None`), which `drift()` does not compare.
        """
        firings: dict[str, datetime] = {}
        queued = self._paged("jobs/queue/list", {"running": "false", "trigger_kind": "schedule"})
        for job in queued:
            path = _opt_str(job, "schedule_path")
            at = _when(job.get("scheduled_for"), "scheduled_for")
            if path is None or at is None or job.get("parent_job") is not None:
                continue
            if path not in firings or at < firings[path]:
                firings[path] = at
        out = []
        for row in self._paged("schedules/list", {}):
            args = row.get("args")
            if args is not None and not isinstance(args, dict):
                raise EngineBlind("bad_response", "args is not an object")
            spec = ScheduleSpec(
                path=_str(row, "path"),
                runnable=_str(row, "script_path"),
                is_flow=_bool(row, "is_flow"),
                cron=_str(row, "schedule"),
                timezone=_str(row, "timezone"),
                enabled=_bool(row, "enabled"),
                args=cast("dict[str, object] | None", args),
            )
            paused = _when(row.get("paused_until"), "paused_until")
            out.append(LiveSchedule(spec, firings.get(spec.path), paused))
        return out

    def runs(self, *, since: datetime, schedule: str | None = None, top_level: bool = True) -> list[Run]:
        """Finished runs that started after `since`, newest START first.

        The server's `order_desc` is not by start time (measured: 646 runs on server 1.890 came back
        out of start order), so the order is set here, and a page boundary cannot reorder it.
        """
        if since.utcoffset() is None:
            raise ValueError("since must carry a timezone")
        params = {"started_after": since.isoformat(), "order_desc": "true"}
        if schedule is not None:
            params["schedule_path"] = schedule
        if top_level:
            params["has_null_parent"] = "true"
        out = []
        for row in self._paged("jobs/completed/list", params):
            created = _when(row.get("created_at"), "created_at")
            if created is None:
                raise EngineBlind("bad_response", "created_at is missing")
            out.append(
                Run(
                    id=_str(row, "id"),
                    runnable=_opt_str(row, "script_path"),
                    state=_state(row),
                    created_at=created,
                    schedule=_opt_str(row, "schedule_path"),
                    parent=_opt_str(row, "parent_job"),
                    started_at=_when(row.get("started_at"), "started_at"),
                    ended_at=_when(row.get("completed_at"), "completed_at"),
                )
            )
        return sorted(out, key=lambda r: r.started_at or r.created_at, reverse=True)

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
