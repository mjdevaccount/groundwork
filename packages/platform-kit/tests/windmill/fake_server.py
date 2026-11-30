"""A `Transport` that answers the four Windmill routes the adapter reads, from a `World`.

It plays the SERVER's part (paging, `started_after`, `schedule_path`, `has_null_parent`,
`running` / `trigger_kind` on the queue) with the shapes of Windmill's OpenAPI, so the adapter's
mapping and paging run against answers of the documented form.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlsplit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from platform_kit.jobs import LiveSchedule, Run
    from platform_kit.testing.jobs import World

TOKEN = "t0ken"
WS = "demo"


def schedule_row(s: LiveSchedule) -> dict[str, object]:
    row: dict[str, object] = {
        "path": s.spec.path,
        "script_path": s.spec.runnable,
        "is_flow": s.spec.is_flow,
        "schedule": s.spec.cron,
        "timezone": s.spec.timezone,
        "enabled": s.spec.enabled,
        "email": "someone@example.invalid",
    }
    if s.spec.args is not None:
        row["args"] = dict(s.spec.args)
    if s.paused_until is not None:
        row["paused_until"] = s.paused_until.isoformat()
    return row


def run_row(r: Run) -> dict[str, object]:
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
        "job_kind": "flow",
    }


class FakeWindmill:
    """Call it as a transport. `calls` records every URL; `extra_queue` adds raw queue rows."""

    def __init__(self, world: World, extra_queue: list[dict[str, object]] | None = None) -> None:
        self.world = world
        self.extra_queue = extra_queue or []
        self.calls: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:  # noqa: PLR0911 - one return per route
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
            return self._page([schedule_row(s) for s in self.world.schedules], q)
        if route == "jobs/queue/list":
            assert q["running"] == "false" and q["trigger_kind"] == "schedule"
            rows: list[dict[str, object]] = [
                {"id": f"q-{s.path}", "schedule_path": s.path, "scheduled_for": s.next_at.isoformat(), "running": False}
                for s in self.world.schedules
                if s.next_at is not None
            ]
            return self._page(rows + self.extra_queue, q)
        if route == "jobs/completed/list":
            return self._page(self._completed(q), q)
        if route.startswith("jobs_u/completed/get_result/"):
            run_id = unquote(route.rsplit("/", 1)[-1])
            if run_id not in self.world.results:
                return 404, b"not found"
            return 200, json.dumps(self.world.results[run_id]).encode()
        return 404, b"no route"  # pragma: no cover - every test names a real route

    def _completed(self, q: Mapping[str, str]) -> list[dict[str, object]]:
        since = datetime.fromisoformat(q["started_after"])
        keep = [
            r
            for r in self.world.runs
            if r.started_at is not None
            and r.started_at > since
            and ("schedule_path" not in q or r.schedule == q["schedule_path"])
            and (q.get("has_null_parent") != "true" or r.parent is None)
        ]
        keep.sort(key=lambda r: r.started_at or since, reverse=q.get("order_desc") == "true")
        return [run_row(r) for r in keep]

    @staticmethod
    def _page(rows: list[dict[str, object]], q: Mapping[str, str]) -> tuple[int, bytes]:
        page, per = int(q["page"]), int(q["per_page"])
        return 200, json.dumps(rows[(page - 1) * per : page * per]).encode()
