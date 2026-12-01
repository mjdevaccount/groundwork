"""platform_kit.service.shed: armed sheds the prefix only; off and unreadable pass through, unreadable counted."""

from __future__ import annotations

import fastapi
import pytest
from fastapi.testclient import TestClient

from platform_kit.service.shed import MaintenanceShed, ShedStats
from platform_kit.windmill.shed import SHED_STATUS


def _app(flag, stats: ShedStats) -> TestClient:
    app = fastapi.FastAPI()

    @app.post("/admin/run/job")
    async def job() -> dict[str, str]:
        return {"ran": "yes"}

    @app.get("/read")
    async def read() -> dict[str, str]:
        return {"read": "yes"}

    app.add_middleware(MaintenanceShed, is_armed=flag, stats=stats)
    return TestClient(app)


async def _armed() -> tuple[bool, str]:
    return True, "deploy"


async def _off() -> tuple[bool, str]:
    return False, ""


async def _broken() -> tuple[bool, str]:
    raise RuntimeError("flag table gone")


def test_armed_sheds_the_run_prefix_with_the_retry_gate_word_and_counts_it() -> None:
    stats = ShedStats()
    c = _app(_armed, stats)
    r = c.post("/admin/run/job")
    assert r.status_code == 503
    assert r.json() == {"status": SHED_STATUS, "reason": "deploy"}
    assert r.headers["retry-after"] == "120"
    assert c.get("/read").json() == {"read": "yes"}, "outside the prefix stays up"
    assert stats == ShedStats(shed_total=1, unreadable_total=0)


def test_off_runs_the_job() -> None:
    stats = ShedStats()
    assert _app(_off, stats).post("/admin/run/job").json() == {"ran": "yes"}
    assert stats == ShedStats()


def test_an_unreadable_flag_fails_open_and_is_counted_and_logged(capsys) -> None:
    stats = ShedStats()
    assert _app(_broken, stats).post("/admin/run/job").json() == {"ran": "yes"}
    assert stats == ShedStats(shed_total=0, unreadable_total=1)
    assert "maintenance_shed_flag_unreadable" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["/admin/runs", "/read"])
def test_the_flag_is_not_even_read_outside_the_prefix(path) -> None:
    stats = ShedStats()
    c = _app(_broken, stats)
    c.request("GET" if path == "/read" else "POST", path)
    assert stats.unreadable_total == 0


async def test_a_non_http_scope_passes_through() -> None:
    seen: list[str] = []

    async def inner(scope, receive, send) -> None:
        seen.append(scope["type"])

    await MaintenanceShed(inner, is_armed=_broken)({"type": "lifespan"}, None, None)
    assert seen == ["lifespan"]
