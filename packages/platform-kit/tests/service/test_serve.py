"""service.serve: the app on the caller's loop, a cancel drained gracefully, a stop budget that fits."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import socket
import threading
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from platform_kit.config import ConfigError
from platform_kit.service.serve import QuietServer, StopBudget, build_server, check_stop_budget, serve_until_cancelled

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def test_must_fire_a_cancel_drains_the_in_flight_request_and_the_lifespan_on_the_callers_loop() -> None:
    port = _free_port()
    seen: dict[str, Any] = {}
    in_flight = threading.Event()
    answered: list[str] = []

    async def slow(_request: Any) -> PlainTextResponse:
        in_flight.set()
        await asyncio.sleep(0.3)
        return PlainTextResponse("done")

    def client() -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/slow", timeout=5) as r:
            answered.append(r.read().decode())

    @contextlib.asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        seen["loop"] = asyncio.get_running_loop()
        yield
        seen["shutdown"] = True

    server = build_server(
        Starlette(routes=[Route("/slow", slow)], lifespan=lifespan), host="127.0.0.1", port=port, log_level="warning"
    )
    run = asyncio.ensure_future(serve_until_cancelled(server))
    while not server.started:
        await asyncio.sleep(0.01)
    t = threading.Thread(target=client, daemon=True)
    t.start()
    await asyncio.to_thread(in_flight.wait, 5)
    run.cancel()  # the stop, as a term guard delivers it
    with pytest.raises(asyncio.CancelledError):
        await run
    await asyncio.to_thread(t.join, 5)
    assert seen["loop"] is asyncio.get_running_loop(), "the app ran on another loop"
    assert seen.get("shutdown"), "the lifespan shutdown never ran: the stop was not graceful"
    assert answered == ["done"], "the in-flight request was dropped by the stop"


async def test_must_fire_a_startup_failure_is_exit_3_in_the_awaiting_task_not_past_the_loop() -> None:
    @contextlib.asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        raise RuntimeError("startup refused")
        yield  # pragma: no cover -- unreachable; makes this an async generator

    server = build_server(
        Starlette(lifespan=lifespan), host="127.0.0.1", port=_free_port(), log_level="critical", lifespan="on"
    )
    with pytest.raises(SystemExit) as exc:
        await serve_until_cancelled(server)
    assert exc.value.code == 3


async def test_a_serve_that_returns_without_starting_is_exit_3() -> None:
    class Never(QuietServer):
        async def serve(self, sockets: Any = None) -> None:
            return None

    with pytest.raises(SystemExit) as exc:
        await serve_until_cancelled(Never(build_server(Starlette()).config))
    assert exc.value.code == 3


async def test_a_server_that_exits_on_its_own_returns() -> None:
    server = build_server(Starlette(), host="127.0.0.1", port=_free_port(), log_level="critical")

    async def stop() -> None:
        while not server.started:
            await asyncio.sleep(0.01)
        server.should_exit = True

    await asyncio.gather(serve_until_cancelled(server), stop())


def test_the_quiet_server_installs_no_signal_handler() -> None:
    before = signal.getsignal(signal.SIGINT)
    with QuietServer(build_server(Starlette()).config).capture_signals():
        assert signal.getsignal(signal.SIGINT) is before


def test_the_budget_defaults_fit_and_set_the_graceful_wait() -> None:
    b = StopBudget()
    assert (b.graceful_s, b.stop_grace_s, b.margin_s) == (8.0, 10.0, 1.0)
    assert build_server(Starlette()).config.timeout_graceful_shutdown == 8
    assert build_server(Starlette(), budget=StopBudget(graceful_s=3)).config.timeout_graceful_shutdown == 3


def test_must_fire_a_graceful_wait_past_the_containers_stop_grace_fails_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SERVE_GRACEFUL_S", "10")  # docker's default grace is 10s: no room left
    with pytest.raises(ConfigError, match="does not fit"):
        StopBudget()
    monkeypatch.setenv("SERVE_STOP_GRACE_S", "30")  # the deployment raised stop_grace_period beside it
    assert StopBudget().stop_grace_s == 30


def test_must_fire_an_explicit_wait_is_held_to_the_same_budget() -> None:
    with pytest.raises(ValueError, match="does not fit"):
        build_server(Starlette(), timeout_graceful_shutdown=660)
    roomy = build_server(Starlette(), budget=StopBudget(stop_grace_s=900), timeout_graceful_shutdown=660)
    assert roomy.config.timeout_graceful_shutdown == 660


@pytest.mark.parametrize(("g", "s", "m"), [(0, 10, 1), (5, 0, 1), (5, 10, -1)])
def test_a_non_positive_number_is_refused(g: float, s: float, m: float) -> None:
    with pytest.raises(ValueError, match="stop budget"):
        check_stop_budget(g, s, m)
