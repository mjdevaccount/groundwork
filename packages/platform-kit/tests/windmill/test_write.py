"""WindmillWriter: every write is audited before it is sent and after it is answered, the value
never leaves the request body, and a failure is one named blind reason -- in both directions."""

from __future__ import annotations

import http.client
import http.server
import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar

import pytest

from platform_kit.jobs import AuditSink, EngineBlind, WriteIntent, value_digest
from platform_kit.windmill._http import urllib_send
from platform_kit.windmill.write import WindmillWriter

from .fake_server import TOKEN, WS

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
SECRET = "s3cret-value"


@dataclass
class Sink:
    """An AuditSink that keeps its rows, and can refuse either half."""

    rows: list[tuple[str, WriteIntent, EngineBlind | None]] = field(default_factory=list)
    refuse_before: bool = False
    refuse_after: bool = False

    def before(self, intent: WriteIntent) -> None:
        if self.refuse_before:
            raise OSError("audit store unwritable")
        self.rows.append(("before", intent, None))

    def after(self, intent: WriteIntent, error: EngineBlind | None) -> None:
        if self.refuse_after:
            raise OSError("audit store unwritable")
        self.rows.append(("after", intent, error))


@dataclass
class Server:
    """A sender answering each request with the next status (the last one repeats)."""

    statuses: list[int]
    calls: list[tuple[str, str, dict[str, str], bytes]] = field(default_factory=list)
    raise_: BaseException | None = None

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes, timeout_s: float
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, dict(headers), body))
        if self.raise_ is not None:
            raise self.raise_
        status = self.statuses[min(len(self.calls), len(self.statuses)) - 1]
        return status, b'"ok"'


def make(server: Server, sink: Sink, **kw: object) -> WindmillWriter:
    opts: dict[str, object] = {
        "token_source": lambda: TOKEN,
        "audit": sink,
        "send": server,
        "sleep": lambda _s: None,
        "clock": lambda: T0,
    }
    return WindmillWriter("http://wm.example.invalid:8000/", WS, **{**opts, **kw})  # type: ignore[arg-type]


def test_the_sink_satisfies_the_port() -> None:
    assert isinstance(Sink(), AuditSink)


# -- the write lands ----------------------------------------------------------------------------------
def test_set_variable_posts_the_value_only_audited_before_and_after() -> None:
    server, sink = Server([200]), Sink()
    make(server, sink).set_variable("u/admin/a key", SECRET)
    [(method, url, headers, body)] = server.calls
    assert method == "POST"
    assert url == "http://wm.example.invalid:8000/api/w/demo/variables/update/u/admin/a%20key"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"value": SECRET}
    intent = WriteIntent("set_variable", "u/admin/a key", T0, value_digest(SECRET))
    assert sink.rows == [("before", intent, None), ("after", intent, None)]


def test_the_audit_row_carries_a_digest_never_the_value() -> None:
    sink = Sink()
    make(Server([200]), sink).set_variable("u/admin/k", SECRET)
    assert SECRET not in repr(sink.rows)
    assert sink.rows[0][1].digest == value_digest(SECRET)
    assert len(value_digest(SECRET)) == 12


def test_a_retryable_status_is_retried_then_lands_with_one_audit_pair() -> None:
    server, sink = Server([503, 502, 200]), Sink()
    make(server, sink).set_variable("u/admin/k", "v")
    assert len(server.calls) == 3
    assert [r[0] for r in sink.rows] == ["before", "after"]
    assert sink.rows[1][2] is None


# -- the write does not land: blind, recorded, raised ------------------------------------------------------
@pytest.mark.parametrize(
    ("statuses", "reason", "status"),
    [([401], "auth", 401), ([403], "auth", 403), ([404], "not_found", 404), ([500], "http", 500), ([503], "http", 503)],
)
def test_a_refused_write_is_recorded_after_and_raised(statuses: list[int], reason: str, status: int) -> None:
    sink = Sink()
    with pytest.raises(EngineBlind) as info:
        make(Server(statuses), sink).set_variable("u/admin/k", SECRET)
    assert (info.value.reason, info.value.status) == (reason, status)
    assert [r[0] for r in sink.rows] == ["before", "after"]
    assert sink.rows[1][2] is info.value
    assert SECRET not in str(info.value)


@pytest.mark.parametrize(
    ("exc", "reason"), [(ConnectionRefusedError(), "unreachable"), (http.client.BadStatusLine("x"), "bad_response")]
)
def test_no_answer_is_blind_and_recorded(exc: BaseException, reason: str) -> None:
    sink = Sink()
    with pytest.raises(EngineBlind) as info:
        make(Server([200], raise_=exc), sink).set_variable("u/admin/k", "v")
    assert info.value.reason == reason
    assert sink.rows[1][2] is info.value


def test_a_sink_that_refuses_before_stops_the_write() -> None:
    server = Server([200])
    with pytest.raises(OSError, match="unwritable"):
        make(server, Sink(refuse_before=True)).set_variable("u/admin/k", "v")
    assert server.calls == []


def test_a_sink_that_refuses_after_is_raised_once_the_write_landed() -> None:
    server = Server([200])
    with pytest.raises(OSError, match="unwritable"):
        make(server, Sink(refuse_after=True)).set_variable("u/admin/k", "v")
    assert len(server.calls) == 1


def test_an_empty_token_is_auth_blind_and_nothing_is_sent() -> None:
    server, sink = Server([200]), Sink()
    with pytest.raises(EngineBlind) as info:
        make(server, sink, token_source=lambda: "").set_variable("u/admin/k", "v")
    assert info.value.reason == "auth"
    assert server.calls == []
    assert sink.rows[1][2] is info.value


# -- construction and arguments ------------------------------------------------------------------------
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
        WindmillWriter(base, ws, token_source=lambda: TOKEN, audit=Sink(), **kw)  # type: ignore[arg-type]


def test_an_empty_path_is_refused_before_the_audit() -> None:
    sink = Sink()
    with pytest.raises(ValueError, match="path"):
        make(Server([200]), sink).set_variable("", "v")
    assert sink.rows == []


# -- the intent value type ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"verb": "delete", "target": "a", "at": T0}, "verb"),
        ({"verb": "set_variable", "target": "", "at": T0}, "target"),
        ({"verb": "set_variable", "target": "a", "at": datetime(2026, 1, 5)}, "timezone"),  # noqa: DTZ001
    ],
)
def test_a_bad_intent_is_refused(kw: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        WriteIntent(**kw)  # type: ignore[arg-type]


# -- the default sender, against a real local HTTP server ---------------------------------------------
class _Post(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str | None, bytes]]]

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.path.endswith("/moved"):
            self.send_response(307)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ok = self.headers.get("Authorization") == f"Bearer {TOKEN}"
        reply = b'"updated"' if ok else b"nope"
        self.send_response(200 if ok else 401)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def post_server() -> Iterator[tuple[str, list[tuple[str, str | None, bytes]]]]:
    handler: type[_Post] = type("_PostSeen", (_Post,), {"seen": []})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", handler.seen
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_urllib_sender_posts_the_body_and_answers_a_non_2xx_alike(
    post_server: tuple[str, list[tuple[str, str | None, bytes]]],
) -> None:
    url, seen = post_server
    sink = Sink()
    WindmillWriter(url, WS, token_source=lambda: TOKEN, audit=sink).set_variable("u/admin/k", "v")
    assert seen == [("/api/w/demo/variables/update/u/admin/k", f"Bearer {TOKEN}", b'{"value": "v"}')]
    assert urllib_send("POST", f"{url}/x", {}, b"{}", 5) == (401, b"nope")


def test_a_redirect_on_a_write_is_answered_never_followed(
    post_server: tuple[str, list[tuple[str, str | None, bytes]]],
) -> None:
    url, seen = post_server
    status, _ = urllib_send("POST", f"{url}/moved", {"Authorization": f"Bearer {TOKEN}"}, b"{}", 5)
    assert status == 307
    assert len(seen) == 1
