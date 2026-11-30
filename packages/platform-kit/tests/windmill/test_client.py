"""WindmillEngine keeps the port's contract against answers of Windmill's documented shape, and
every failure lands in one named blind reason: never a bare exception, never an empty answer."""

from __future__ import annotations

import http.server
import json
import socket
import socketserver
import threading
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

import pytest

from platform_kit.jobs import Engine, EngineBlind, LiveSchedule, Run, ScheduleSpec
from platform_kit.jobs.judge import silent
from platform_kit.testing.jobs import EngineConformance, World, sample_world
from platform_kit.windmill.client import WHOLE, WindmillEngine, urllib_transport

from .fake_server import PARENT, TOKEN, WS, FakeWindmill, queue_row

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


def make(transport: object, **kw: object) -> WindmillEngine:
    opts: dict[str, object] = {
        "token_source": lambda: TOKEN,
        "transport": transport,
        "sleep": lambda _s: None,
        "clock": lambda: T0,
    }
    return WindmillEngine("http://wm.example.invalid:8000/", WS, **{**opts, **kw})  # type: ignore[arg-type]


class TestWindmillEngine(EngineConformance):
    """The shared suite, against a fake that answers in server 1.890's row shapes."""

    def engine(self, world: World) -> Engine:
        return make(FakeWindmill(world))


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


@pytest.mark.parametrize("read", ["schedules", "runs"])
def test_a_listing_that_fills_one_answer_is_truncated(read: str) -> None:
    engine = make(answer(200, [{}] * WHOLE))
    call = engine.schedules if read == "schedules" else (lambda: engine.runs(since=T0))
    with pytest.raises(EngineBlind, match=f"filled one {WHOLE}-row answer") as info:
        call()
    assert info.value.reason == "truncated"


def test_every_listing_is_one_request_for_the_whole_listing() -> None:
    server = FakeWindmill(sample_world())
    engine = make(server)
    engine.schedules()
    engine.runs(since=T0)
    queue, listing, get, runs = server.calls
    assert "/jobs/queue/list?" in queue and "has_null_parent=true" in queue
    assert "/schedules/list?" in listing and "/schedules/get/f/demo/c" in get
    assert "/jobs/completed/list?" in runs
    assert all(f"page=1&per_page={WHOLE}" in url for url in (queue, listing, runs))


def test_a_queue_that_moves_while_it_is_read_hides_no_schedule() -> None:
    # The queue is ordered by created_at DESC and moves while it is read: a worker takes a due
    # firing and queues the next one at the top. Offset paging would skip f/s/2 entirely.
    now = T0
    sched = [{**GOOD_SCHEDULE, "path": f"f/s/{i}", "script_path": f"f/s/{i}"} for i in range(3)]
    queue = [
        queue_row("f/s/0", now + timedelta(hours=1), created_at=now - timedelta(minutes=1)),
        queue_row("f/s/1", now + timedelta(hours=1), created_at=now - timedelta(minutes=2)),
        queue_row("f/s/2", now, created_at=now - timedelta(days=1)),
    ]
    reads = {"queue": 0}

    def moving(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        q = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))
        page, per = int(q["page"]), int(q["per_page"])
        if "/jobs/queue/list" in url:
            reads["queue"] += 1
            if reads["queue"] == 2:
                queue[:] = [r for r in queue if r["schedule_path"] != "f/s/2"]
                queue.append(queue_row("f/s/2", now + timedelta(days=1), created_at=now))
            rows = sorted(queue, key=lambda r: str(r["created_at"]), reverse=True)
        else:
            rows = sched
        return 200, json.dumps(rows[(page - 1) * per : page * per]).encode()

    live = make(moving, clock=lambda: now - timedelta(hours=1)).schedules()
    assert all(s.next_at is not None for s in live), live


def test_a_schedule_listed_twice_is_one_or_blind() -> None:
    assert len(make(listing([GOOD_SCHEDULE, GOOD_SCHEDULE])).schedules()) == 1
    engine = make(listing([GOOD_SCHEDULE, {**GOOD_SCHEDULE, "enabled": False}]))
    assert blind_reason(engine.schedules)[0] == "bad_response"


GOOD_SCHEDULE: dict[str, object] = {
    "path": "f/x/a",
    "script_path": "f/x/a",
    "is_flow": True,
    "schedule": "0 0 * * * *",
    "timezone": "UTC",
    "enabled": True,
}


def listing(
    schedules: list[dict[str, object]],
    queue: list[dict[str, object]] | None = None,
    full: dict[str, object] | None = None,
) -> object:
    """Answers the listing, the queue, and `schedules/get/{path}` with `full` (default: the
    listing row of that path, the way `Schedule` extends `ScheduleLight`)."""

    def transport(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        if "/schedules/get/" in url:
            path = url.split("/schedules/get/", 1)[1]
            row = full if full is not None else next(r for r in schedules if r["path"] == path)
            return 200, json.dumps(row).encode()
        return 200, json.dumps((queue or []) if "/jobs/queue/list" in url else schedules).encode()

    return transport


@pytest.mark.parametrize(
    ("patch", "detail"),
    [
        ({"path": ""}, "path is missing"),
        ({"script_path": 7}, "script_path is missing"),
        ({"is_flow": "yes"}, "is_flow is missing"),
        ({"args": [1]}, "args is not an object"),
    ],
)
def test_a_malformed_schedule_is_bad_response(patch: dict[str, object], detail: str) -> None:
    engine = make(listing([{**GOOD_SCHEDULE, **patch}]))
    with pytest.raises(EngineBlind, match=detail) as info:
        engine.schedules()
    assert info.value.reason == "bad_response"


@pytest.mark.parametrize(
    ("full", "detail"),
    [
        ([GOOD_SCHEDULE], "is not an object"),
        ({**GOOD_SCHEDULE, "paused_until": 5}, "paused_until is not a timestamp"),
        ({**GOOD_SCHEDULE, "paused_until": "soon"}, "is not ISO-8601"),
        ({**GOOD_SCHEDULE, "paused_until": "2026-01-05T12:00:00"}, "has no timezone"),
    ],
)
def test_a_malformed_schedule_read_is_bad_response(full: object, detail: str) -> None:
    engine = make(listing([GOOD_SCHEDULE], full=full))  # type: ignore[arg-type]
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
        {"schedule_path": "f/x/a", "scheduled_for": sooner, "is_flow_step": False, "started_at": None},
        {"schedule_path": "f/x/a", "scheduled_for": T0.isoformat(), "is_flow_step": True},  # a step
        # a running flow put back in the queue between steps, holding its original scheduled_for
        {"schedule_path": "f/x/a", "scheduled_for": T0.isoformat(), "started_at": T0.isoformat()},
        {"schedule_path": "", "scheduled_for": T0.isoformat()},  # no schedule
        {"schedule_path": "f/x/a", "scheduled_for": None},  # no time
        {"schedule_path": "f/x/a", "scheduled_for": (T0 + timedelta(hours=3)).isoformat()},
    ]
    (got,) = make(listing([GOOD_SCHEDULE], queue)).schedules()
    assert got == LiveSchedule(
        ScheduleSpec("f/x/a", "f/x/a", True, "0 0 * * * *", "UTC", True), T0 + timedelta(hours=1)
    )


def test_a_flow_step_in_the_real_queue_shape_is_not_the_next_firing() -> None:
    # Server 1.890 answers no parent_job on a queue row, and a flow's steps carry the flow's
    # schedule_path: top level must be asked of the server, or the step reads as the firing.
    step = {**queue_row("f/x/a", T0), "is_flow_step": True, PARENT: "p-1"}
    sneaky = {**queue_row("f/x/a", T0 - timedelta(hours=1)), PARENT: "p-2"}  # a child not marked a step
    world = World(
        schedules=[LiveSchedule(ScheduleSpec("f/x/a", "f/x/a", True, "c", "UTC", True), T0 + timedelta(hours=1))]
    )
    (got,) = make(FakeWindmill(world, extra_queue=[step, sneaky])).schedules()
    assert got.next_at == T0 + timedelta(hours=1)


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


def test_runs_are_one_request_and_one_run_per_id() -> None:
    # Offset paging over created_at DESC (no tiebreak) can repeat a row and hide another when a run
    # joins the window, or two runs tie, across a page boundary: so the window is one request.
    rows = [{**RUN, "id": f"r{i}", "started_at": (T0 + timedelta(minutes=10 - i)).isoformat()} for i in range(1, 5)]
    calls: list[str] = []

    def once(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
        calls.append(url)
        return 200, json.dumps([*rows, rows[0]]).encode()

    ids = [r.id for r in make(once).runs(since=T0)]
    assert ids == ["r1", "r2", "r3", "r4"]
    assert len(calls) == 1 and f"page=1&per_page={WHOLE}" in calls[0]


def test_runs_are_ordered_by_start_whatever_order_the_server_sends() -> None:
    rows = [
        {**RUN, "id": "early", "started_at": "2026-01-05T12:01:00Z"},
        {**RUN, "id": "never", "created_at": "2026-01-05T12:02:00Z"},
        {**RUN, "id": "late", "started_at": "2026-01-05T12:03:00Z"},
    ]
    assert [r.id for r in make(completed(rows)).runs(since=T0)] == ["late", "never", "early"]


# -- answers that are not HTTP, and redirects, against real sockets ------------------------------------
class _Raw(socketserver.BaseRequestHandler):
    reply = b""

    def handle(self) -> None:
        self.request.recv(65536)
        self.request.sendall(self.reply)
        self.request.shutdown(socket.SHUT_WR)


@pytest.fixture
def raw_server() -> Iterator[tuple[str, type[_Raw]]]:
    handler = type("_RawReply", (_Raw,), {})
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", handler
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize(
    "reply",
    [
        b"garbage\r\n\r\n",  # BadStatusLine
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort",  # IncompleteRead on the body
        b"HTTP/1.1 500 Oops\r\nContent-Length: 100\r\n\r\nshort",  # IncompleteRead inside HTTPError
    ],
)
def test_an_answer_that_is_not_http_is_bad_response(raw_server: tuple[str, type[_Raw]], reply: bytes) -> None:
    url, handler = raw_server
    handler.reply = reply
    engine = WindmillEngine(url, WS, token_source=lambda: TOKEN, timeout_s=5, retries=0)
    assert blind_reason(engine.version)[0] == "bad_response"


class _Sink(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[str | None]]

    def do_GET(self) -> None:
        self.seen.append(self.headers.get("Authorization"))
        body = b"v-elsewhere"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_a_redirect_is_never_followed_and_the_token_never_leaves(local_server: str) -> None:
    sink: type[_Sink] = type("_SinkSeen", (_Sink,), {"seen": []})
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), sink)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    target = f"http://127.0.0.1:{other.server_address[1]}/api/version"

    class _Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    src = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=src.serve_forever, daemon=True).start()
    try:
        engine = WindmillEngine(f"http://127.0.0.1:{src.server_address[1]}", WS, token_source=lambda: TOKEN)
        assert blind_reason(engine.version) == ("http", 302)
        assert sink.seen == []
    finally:
        for srv in (src, other):
            srv.shutdown()
            srv.server_close()


# -- the pause: not in the listing, read where it can change a verdict ----------------------------------
def paused_world(*, next_at: datetime | None, enabled: bool = True) -> World:
    spec = ScheduleSpec("f/x/a", "f/x/a", True, "0 0 * * * *", "UTC", enabled)
    return World(schedules=[LiveSchedule(spec, next_at, T0 + timedelta(days=2))])


def test_a_paused_schedule_with_nothing_queued_is_not_silent() -> None:
    # Server 1.890's schedules/list (ScheduleLight) carries no paused_until: read from the listing
    # alone, a paused schedule is indistinguishable from one that stopped firing.
    server = FakeWindmill(paused_world(next_at=None))
    live = make(server).schedules()
    assert live[0].paused_until == T0 + timedelta(days=2)
    assert silent(live, T0) == []
    assert server.gets == ["f/x/a"]


@pytest.mark.parametrize(
    ("next_at", "enabled", "read"),
    [
        (T0 + timedelta(minutes=1), True, False),  # a firing still ahead: the pause changes nothing
        (T0, True, True),  # a firing already due: overdue unless paused
        (None, False, False),  # disabled: never judged
    ],
)
def test_the_pause_is_read_only_where_it_can_change_a_verdict(
    next_at: datetime | None, enabled: bool, read: bool
) -> None:
    server = FakeWindmill(paused_world(next_at=next_at, enabled=enabled))
    (got,) = make(server).schedules()
    assert server.gets == (["f/x/a"] if read else [])
    assert got.paused_until == (T0 + timedelta(days=2) if read else None)


def test_a_schedule_gone_between_the_listing_and_its_read_is_not_found() -> None:
    engine = make(listing([GOOD_SCHEDULE], full={}))
    engine_404 = make(
        lambda url, headers, timeout_s: (
            (404, b"gone")
            if "/schedules/get/" in url
            else (200, json.dumps([GOOD_SCHEDULE] if "/schedules/list" in url else []).encode())
        )
    )
    assert blind_reason(engine_404.schedules) == ("not_found", 404)
    assert engine.schedules()[0].paused_until is None
