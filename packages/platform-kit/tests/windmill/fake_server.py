"""A `Transport` that answers the Windmill routes the adapter reads, from a `World`.

It plays the SERVER's part (paging, `started_after`, `schedule_path`, `has_null_parent`,
`running` / `trigger_kind` on the queue) with the row shapes server 1.890 answers, read from its
source: a queue row is `ListableQueuedJob` (jobs.rs) -- it carries `is_flow_step` and NO
`parent_job`, and a flow's steps carry the flow's `schedule_path` -- ordered by `created_at` DESC
(query.rs `list_queue_jobs_query`). Paging is the server's: the queue answers `MAX_PER_PAGE` rows
when no size is asked (`paginate_without_limits`), the other listings `DEFAULT_PER_PAGE`, and an
asked-for size is clamped to `MAX_PER_PAGE` (`paginate`). The flow and script listings
(`list_flows`, `list_scripts`) carry no schema; `flows/get` and `scripts/get/p` do. `job_kinds` on
the completed listing is an IN list, or NOT IN when every value carries `!` (query.rs).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlsplit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from platform_kit.jobs import LiveSchedule, Run, Runnable
    from platform_kit.testing.jobs import World

TOKEN = "t0ken"
WS = "demo"
MAX_PER_PAGE = 10_000
DEFAULT_PER_PAGE = 1_000
#: a key of an `extra_queue` row the server keeps and never answers: the row's parent job
PARENT = "_parent"


def schedule_row(s: LiveSchedule) -> dict[str, object]:
    """A `schedules/list` row (`ScheduleLight`): no `args`, no `paused_until`."""
    return {
        "path": s.spec.path,
        "script_path": s.spec.runnable,
        "is_flow": s.spec.is_flow,
        "schedule": s.spec.cron,
        "timezone": s.spec.timezone,
        "enabled": s.spec.enabled,
        "edited_by": "someone",
        "edited_at": "2026-01-01T00:00:00Z",
        "workspace_id": WS,
        "summary": None,
        "extra_perms": {},
    }


def schedule_full(s: LiveSchedule) -> dict[str, object]:
    """A `schedules/get/{path}` row (`Schedule`): it does carry `args` and `paused_until`."""
    return {
        **schedule_row(s),
        "args": None if s.spec.args is None else dict(s.spec.args),
        "paused_until": s.paused_until.isoformat() if s.paused_until else None,
    }


def runnable_row(r: Runnable) -> dict[str, object]:
    """A `flows/list` (`ListableFlow`) or `scripts/list` (`ListableScript`) row: no schema."""
    stamp = "edited_at" if r.is_flow else "created_at"
    return {
        "workspace_id": WS,
        "path": r.path,
        "summary": "",
        stamp: r.edited_at.isoformat() if r.edited_at else None,
        "archived": False,
        "extra_perms": {},
        "starred": False,
    }


def runnable_full(r: Runnable) -> dict[str, object]:
    """A `flows/get/{path}` or `scripts/get/p/{path}` row: it carries the input schema."""
    schema = None if r.inputs is None else {"type": "object", "properties": {k: dict(v) for k, v in r.inputs.items()}}
    return {**runnable_row(r), "schema": schema, "draft_only": False}


def run_row(r: Run, kind: str = "flow") -> dict[str, object]:
    return {
        "id": r.id,
        "script_path": r.runnable,
        "success": r.state in ("success", "skipped"),
        "canceled": r.state == "canceled",
        "is_skipped": r.state == "skipped",
        "created_at": r.created_at.isoformat().replace("+00:00", "Z"),
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "completed_at": r.ended_at.isoformat() if r.ended_at else None,
        "schedule_path": r.schedule,
        "parent_job": r.parent,
        "job_kind": kind,
    }


def queue_row(path: str, at: datetime, *, created_at: datetime | None = None) -> dict[str, object]:
    """A top-level scheduled firing as `jobs/queue/list` answers it (`ListableQueuedJob`)."""
    return {
        "id": f"q-{path}-{at.isoformat()}",
        "running": False,
        "canceled": False,
        "created_by": "schedule",
        "created_at": (created_at or at).isoformat(),
        "started_at": None,
        "scheduled_for": at.isoformat(),
        "script_hash": None,
        "script_path": path,
        "args": None,
        "job_kind": "flow",
        "schedule_path": path,
        "is_flow_step": False,
        "language": None,
        "email": "someone@example.invalid",
        "suspend": None,
        "tag": "flow",
        "priority": None,
        "workspace_id": WS,
    }


class FakeWindmill:
    """Call it as a transport. `calls` records every URL; `extra_queue` adds queue rows (a `PARENT`
    key marks a flow step: filtered by `has_null_parent`, never answered)."""

    def __init__(
        self,
        world: World,
        extra_queue: list[dict[str, object]] | None = None,
        *,
        extra_completed: list[tuple[Run, str]] | None = None,
        variables: Mapping[str, object] | None = None,
    ) -> None:
        self.world = world
        self.extra_queue = extra_queue or []
        #: finished jobs of another kind (a lockfile resolution, a preview): (run, job_kind)
        self.extra_completed = extra_completed or []
        self.variables = dict(variables or {})
        self.calls: list[str] = []
        self.gets: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:  # noqa: PLR0911, PLR0912 - one branch and return per route
        self.calls.append(url)
        if self.world.blind is not None:
            raise OSError("connection refused")
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, b"Unauthorized"
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        route = parts.path.removeprefix(f"/api/w/{WS}/")
        if parts.path == "/api/version":
            return 200, f"{self.world.version}\n".encode()
        if route == "schedules/list":
            return self._page([schedule_row(s) for s in self.world.schedules], q, DEFAULT_PER_PAGE)
        if route.startswith("schedules/get/"):
            path = unquote(route.removeprefix("schedules/get/"))
            self.gets.append(path)
            for s in self.world.schedules:
                if s.path == path:
                    return 200, json.dumps(schedule_full(s)).encode()
            return 404, b"not found"
        if route == "jobs/queue/list":
            assert q["running"] == "false" and q["trigger_kind"] == "schedule"
            rows = [queue_row(s.path, s.next_at) for s in self.world.schedules if s.next_at is not None]
            rows += self.extra_queue
            if q.get("has_null_parent") == "true":
                rows = [r for r in rows if r.get(PARENT) is None]
            rows.sort(key=lambda r: str(r.get("created_at", "")), reverse=True)
            return self._page([{k: v for k, v in r.items() if k != PARENT} for r in rows], q, MAX_PER_PAGE)
        named = self._named(route, q)
        if named is not None:
            return named
        if route == "jobs/completed/list":
            return self._page(self._completed(q), q, DEFAULT_PER_PAGE)
        if route.startswith("jobs_u/completed/get_result/"):
            run_id = unquote(route.rsplit("/", 1)[-1])
            if run_id not in self.world.results:
                return 404, b"not found"
            return 200, json.dumps(self.world.results[run_id]).encode()
        return 404, b"no route"  # pragma: no cover - every test names a real route

    def _named(self, route: str, q: Mapping[str, str]) -> tuple[int, bytes] | None:
        """The runnable listings, one runnable, one variable; None: not one of these routes."""
        if route in ("flows/list", "scripts/list"):
            flows = route == "flows/list"
            rows = [runnable_row(r) for r in self.world.runnables if r.is_flow == flows]
            return self._page(rows, q, DEFAULT_PER_PAGE)
        for prefix, flows in (("flows/get/", True), ("scripts/get/p/", False)):
            if route.startswith(prefix):
                path = unquote(route.removeprefix(prefix))
                found = [r for r in self.world.runnables if r.path == path and r.is_flow == flows]
                return (200, json.dumps(runnable_full(found[0])).encode()) if found else (404, b"not found")
        if route.startswith("variables/get_value/"):
            path = unquote(route.removeprefix("variables/get_value/"))
            return (200, json.dumps(self.variables[path]).encode()) if path in self.variables else (404, b"not found")
        return None

    def _completed(self, q: Mapping[str, str]) -> list[dict[str, object]]:
        since = datetime.fromisoformat(q["started_after"])
        kinds = q.get("job_kinds", "").split(",") if q.get("job_kinds") else []
        negated = bool(kinds) and all(k.startswith("!") for k in kinds)
        names = {k.removeprefix("!") for k in kinds}
        rows = [(r, "flow") for r in self.world.runs] + self.extra_completed
        keep = [
            (r, kind)
            for r, kind in rows
            if r.started_at is not None
            and r.started_at > since
            and ("schedule_path" not in q or r.schedule == q["schedule_path"])
            and ("script_path_exact" not in q or r.runnable == q["script_path_exact"])
            and (q.get("has_null_parent") != "true" or r.parent is None)
            and (not names or (kind not in names if negated else kind in names))
        ]
        keep.sort(key=lambda rk: rk[0].started_at or since, reverse=q.get("order_desc") == "true")
        return [run_row(r, kind) for r, kind in keep]

    @staticmethod
    def _page(rows: list[dict[str, object]], q: Mapping[str, str], default: int) -> tuple[int, bytes]:
        page = max(int(q.get("page", "1")), 1)
        per = min(max(int(q.get("per_page", str(default))), 1), MAX_PER_PAGE)
        return 200, json.dumps(rows[(page - 1) * per : page * per]).encode()
