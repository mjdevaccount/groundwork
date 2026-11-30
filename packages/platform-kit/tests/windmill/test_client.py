"""WindmillEngine keeps the port's contract against answers of Windmill's documented shape, and
every failure lands in one named blind reason: never a bare exception, never an empty answer."""

from __future__ import annotations

import http.server
import json
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from platform_kit.jobs import Engine, EngineBlind, LiveSchedule, Run, ScheduleSpec
from platform_kit.testing.jobs import EngineConformance, World, sample_world
from platform_kit.windmill.client import WindmillEngine, urllib_transport

from .fake_server import TOKEN, WS, FakeWindmill

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


def make(transport: object, **kw: object) -> WindmillEngine:
    opts: dict[str, object] = {"token_source": lambda: TOKEN, "transport": transport, "sleep": lambda _s: None}
    return WindmillEngine("http://wm.example.invalid:8000/", WS, **{**opts, **kw})  # type: ignore[arg-type]


class TestWindmillEngine(EngineConformance):
    """The shared suite, paged two rows at a time so every listing crosses a page boundary."""

    def engine(self, world: World) -> Engine:
        return make(FakeWindmill(world), per_page=2)


def answer(status: int, body: object) -> object:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return lambda url, headers, timeout_s: (status, raw)


def blind_reason(call: object) -> tuple[str, int | None]:
    with pytest.raises(EngineBlind) as info:
        call()  # type: ignore[operator]
    return info.value.reason, info.value.status


# -- construction -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("base", "ws", "kw"),
    [
        ("ftp://x", WS, {}),
        ("http://", WS, {}),
        ("http://x", "", {}),
        ("http://x", WS, {"per_page": 0}),
        ("http://x", WS, {"max_pages": 0}),
        ("http://x", WS, {"retries": -1}),
        ("http://x", WS, {"timeout_s": 0}),
    ],
)
def test_a_bad_construction_is_refused(base: str, ws: str, kw: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="must"):
        WindmillEngine(base, ws, token_source=lambda: TOKEN, **kw)  # type: ignore[arg-type]


def test_urls_carry_the_api_prefix_the_workspace_and_a_quoted_id() -> None:
    server = FakeWindmill(World(results={"a/b c": 1}))
    engine = make(server)
    assert engine.result("a/b c") == 1
    assert server.calls == ["http://wm.example.invalid:8000/api/w/demo/jobs_u/completed/get_result/a%2Fb%20c"]


# -- the token --------------------------------------------------------------------------------------
def test_the_token_is_read_on_every_request_and_never_echoed() -> None:
    tokens = iter([TOKEN, "rotated-secret"])
    engine = make(FakeWindmill(sample_world()), token_source=lambda: next(tokens))
    assert engine.version() == "v1.2.3"
    with pytest.raises(EngineBlind) as info:
        engine.version()
    assert (info.value.reason, info.value.status) == ("auth", 401)
    assert "rotated-secret" not in str(info.value)


def test_an_empty_token_is_blind_before_any_request() -> None:
    server = FakeWindmill(sample_world())
    assert blind_reason(make(server, token_source=lambda: "").version) == ("auth", None)
    assert server.calls == []


# -- status classification --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("status", "reason"), [(401, "auth"), (403, "auth"), (404, "not_found"), (500, "http"), (400, "http")]
)
def test_a_non_2xx_answer_is_classified(status: int, reason: str) -> None:
    assert blind_reason(make(answer(status, b"no")).version) == (reason, status)


def test_a_retryable_status_is_retried_with_backoff_then_answers() -> None:
    answers = iter([(503, b""), (429, b""), (200, b"v9\n")])
    slept: list[float] = []
    engine = make(lambda url, headers, timeout_s: next(answers), sleep=slept.append, backoff_s=0.25)
    assert engine.version() == "v9"
    assert slept == [0.25, 0.5]


def test_retries_run_out_on_a_retryable_status() -> None:
    calls: list[str] = []

    def always_502(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        calls.append(url)
        return 502, b""

    assert blind_reason(make(always_502, retries=1).version) == ("http", 502)
    assert len(calls) == 2


def test_no_answer_is_unreachable() -> None:
    def refused(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        raise ConnectionRefusedError

    assert blind_reason(make(refused).version) == ("unreachable", None)


# -- answers of the wrong shape ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [b"not json", {"not": "a list"}, [1, 2]],
)
def test_a_listing_that_is_not_a_list_of_objects_is_bad_response(body: object) -> None:
    assert blind_reason(make(answer(200, body)).schedules)[0] == "bad_response"


def test_a_version_that_is_not_utf8_is_bad_response() -> None:
    assert blind_reason(make(answer(200, b"\xff\xfe")).version)[0] == "bad_response"


def test_a_listing_that_never_ends_is_truncated() -> None:
    engine = make(answer(200, [{"id": "x"}]), per_page=1, max_pages=3)
    with pytest.raises(EngineBlind, match="did not end within 3 pages") as info:
        engine.schedules()
    assert info.value.reason == "truncated"


GOOD_SCHEDULE: dict[str, object] = {
    "path": "f/x/a",
    "script_path": "f/x/a",
    "is_flow": True,
    "schedule": "0 0 * * * *",
    "timezone": "UTC",
    "enabled": True,
}


def listing(schedules: list[dict[str, object]], queue: list[dict[str, object]] | None = None) -> object:
    def transport(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        rows = (queue or []) if "/jobs/queue/list" in url else schedules
        return 200, json.dumps(rows if "page=1&" in url else []).encode()

    return transport


@pytest.mark.parametrize(
    ("patch", "detail"),
    [
        ({"path": ""}, "path is missing"),
        ({"script_path": 7}, "script_path is missing"),
        ({"is_flow": "yes"}, "is_flow is missing"),
        ({"args": [1]}, "args is not an object"),
        ({"paused_until": 5}, "paused_until is not a timestamp"),
        ({"paused_until": "soon"}, "is not ISO-8601"),
        ({"paused_until": "2026-01-05T12:00:00"}, "has no timezone"),
    ],
)
def test_a_malformed_schedule_is_bad_response(patch: dict[str, object], detail: str) -> None:
    engine = make(listing([{**GOOD_SCHEDULE, **patch}]))
    with pytest.raises(EngineBlind, match=detail) as info:
        engine.schedules()
    assert info.value.reason == "bad_response"


def test_listing_args_absent_or_null_are_unknown() -> None:
    engine = make(listing([GOOD_SCHEDULE, {**GOOD_SCHEDULE, "path": "f/x/b", "args": None}]))
    assert [s.spec.args for s in engine.schedules()] == [None, None]


def test_the_earliest_top_level_scheduled_firing_wins() -> None:
    later, sooner = (T0 + timedelta(hours=2)).isoformat(), (T0 + timedelta(hours=1)).isoformat()
    queue: list[dict[str, object]] = [
        {"schedule_path": "f/x/a", "scheduled_for": later},
        {"schedule_path": "f/x/a", "scheduled_for": sooner},
        {"schedule_path": "f/x/a", "scheduled_for": T0.isoformat(), "parent_job": "p-1"},  # a step
        {"schedule_path": "", "scheduled_for": T0.isoformat()},  # no schedule
        {"schedule_path": "f/x/a", "scheduled_for": None},  # no time
        {"schedule_path": "f/x/a", "scheduled_for": (T0 + timedelta(hours=3)).isoformat()},
    ]
    (got,) = make(listing([GOOD_SCHEDULE], queue)).schedules()
    assert got == LiveSchedule(
        ScheduleSpec("f/x/a", "f/x/a", True, "0 0 * * * *", "UTC", True), T0 + timedelta(hours=1)
    )


def test_a_queue_row_with_a_non_string_schedule_path_is_bad_response() -> None:
    engine = make(listing([GOOD_SCHEDULE], [{"schedule_path": 3, "scheduled_for": T0.isoformat()}]))
    assert blind_reason(engine.schedules)[0] == "bad_response"


# -- runs -------------------------------------------------------------------------------------------
def completed(rows: list[dict[str, object]]) -> object:
    return lambda url, headers, timeout_s: (200, json.dumps(rows if "page=1&" in url else []).encode())


RUN: dict[str, object] = {"id": "r1", "success": True, "created_at": "2026-01-05T12:00:00.123456789Z"}


def test_states_canceled_and_skipped_win_over_success() -> None:
    rows = [{**RUN, "canceled": True, "success": False}, {**RUN, "id": "r2", "is_skipped": True}, {**RUN, "id": "r3"}]
    got = make(completed(rows)).runs(since=T0)
    assert [(r.id, r.state) for r in got] == [("r1", "canceled"), ("r2", "skipped"), ("r3", "success")]
    assert got[0] == Run("r1", "canceled", datetime(2026, 1, 5, 12, 0, 0, 123456, tzinfo=UTC))


@pytest.mark.parametrize(
    ("patch", "detail"),
    [
        ({"created_at": None}, "created_at is missing"),
        ({"success": None}, "success is missing"),
        ({"parent_job": 1}, "parent_job is not a string"),
    ],
)
def test_a_malformed_run_is_bad_response(patch: dict[str, object], detail: str) -> None:
    with pytest.raises(EngineBlind, match=detail):
        make(completed([{**RUN, **patch}])).runs(since=T0)


def test_runs_ask_the_server_for_the_window_the_schedule_and_top_level() -> None:
    server = FakeWindmill(World())
    make(server).runs(since=T0, schedule="f/x/a")
    make(server).runs(since=T0, top_level=False)
    first, second = server.calls
    assert "started_after=2026-01-05T12%3A00%3A00%2B00%3A00" in first
    assert "schedule_path=f%2Fx%2Fa" in first and "has_null_parent=true" in first and "order_desc=true" in first
    assert "schedule_path" not in second and "has_null_parent" not in second


def test_a_naive_since_and_an_empty_run_id_are_refused_before_any_request() -> None:
    server = FakeWindmill(World())
    with pytest.raises(ValueError, match="since"):
        make(server).runs(since=T0.replace(tzinfo=None))
    with pytest.raises(ValueError, match="run_id"):
        make(server).result("")
    assert server.calls == []


# -- the default transport, against a real local HTTP server ---------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        ok = self.path == "/api/version" and self.headers.get("Authorization") == f"Bearer {TOKEN}"
        body = b"v1.0.0" if ok else b"nope"
        self.send_response(200 if ok else 403)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def local_server() -> Iterator[str]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_urllib_transport_returns_a_2xx_and_a_non_2xx_alike(local_server: str) -> None:
    assert urllib_transport(f"{local_server}/api/version", {"Authorization": f"Bearer {TOKEN}"}, 5) == (200, b"v1.0.0")
    assert urllib_transport(f"{local_server}/api/version", {}, 5) == (403, b"nope")
    engine = WindmillEngine(local_server, WS, token_source=lambda: TOKEN)
    assert engine.version() == "v1.0.0"
    assert blind_reason(WindmillEngine(local_server, WS, token_source=lambda: "wrong").version) == ("auth", 403)


def test_a_closed_port_is_unreachable() -> None:
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    srv.server_close()
    engine = WindmillEngine(f"http://127.0.0.1:{port}", WS, token_source=lambda: TOKEN, timeout_s=2)
    assert blind_reason(engine.version) == ("unreachable", None)


def test_runs_are_ordered_by_start_whatever_order_the_server_sends() -> None:
    rows = [
        {**RUN, "id": "early", "started_at": "2026-01-05T12:01:00Z"},
        {**RUN, "id": "never", "created_at": "2026-01-05T12:02:00Z"},
        {**RUN, "id": "late", "started_at": "2026-01-05T12:03:00Z"},
    ]
    assert [r.id for r in make(completed(rows)).runs(since=T0)] == ["late", "never", "early"]
