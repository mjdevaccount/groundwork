"""Serve an ASGI app on the CALLER's event loop, with one signal owner and a stop budget that fits the
container's (extra `[service]`).

`uvicorn.run(app)` owns its own loop and its own SIGTERM handler. Inside a process that already runs
one loop -- a unit of work opened on it, a database engine bound to it -- that is a second loop beside
the first (an asyncpg connection is bound to the loop that opened it) and a second signal owner racing
the first. This module awaits `uvicorn.Server.serve()` on the caller's loop instead:

    build_server(app, budget=, **uvicorn_kw) -> QuietServer  uvicorn with signal capture switched off
    serve_until_cancelled(server)                            a cancel of the awaiting task becomes
                                                             uvicorn's GRACEFUL shutdown, then re-raises
    StopBudget                                               the stop budget as config knobs

THE ONE SIGNAL OWNER is the caller's: whatever turns SIGTERM into a cancel of the run (a term guard).
The cancel is converted into `should_exit` -- stop accepting, finish in-flight requests up to
`timeout_graceful_shutdown`, run the lifespan shutdown -- and only then re-raised, so whatever the
caller closes on cancel closes after the app stopped, on the loop that opened it. A server that never
started raises `SystemExit(3)`, uvicorn.run's own contract, so a supervisor restarts it.

THE STOP BUDGET. The graceful wait must END before the container's stop grace does, or the platform's
SIGKILL lands mid-drain and nothing closes. The two numbers usually live in two places (the service's
code, the deployment's `stop_grace_period`) and nothing compares them. `StopBudget` holds BOTH as knobs
(the deployment sets `SERVE_STOP_GRACE_S` beside its `stop_grace_period`), refuses at construction a
graceful wait plus margin that does not fit, and `build_server` checks the wait it actually passes to
uvicorn (an explicit `timeout_graceful_shutdown` included) against the same budget.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Self

import uvicorn
from pydantic import model_validator

from platform_kit.config import Domain, knob
from platform_kit.config import KnobClass as K

if TYPE_CHECKING:
    from collections.abc import Generator

#: uvicorn.run's exit code for a server that never started. Its home module moved between uvicorn
#: releases (absent from `uvicorn.config` at the floor), so the value is pinned here.
STARTUP_FAILURE = 3

__all__ = ["STARTUP_FAILURE", "QuietServer", "StopBudget", "build_server", "check_stop_budget", "serve_until_cancelled"]


def check_stop_budget(graceful_s: float, stop_grace_s: float, margin_s: float) -> None:
    """Raise ValueError unless `graceful_s + margin_s <= stop_grace_s` (and every number is sane)."""
    if graceful_s <= 0 or stop_grace_s <= 0 or margin_s < 0:
        raise ValueError(f"stop budget: graceful {graceful_s}s, stop grace {stop_grace_s}s, margin {margin_s}s")
    if graceful_s + margin_s > stop_grace_s:
        raise ValueError(
            f"stop budget: a graceful wait of {graceful_s}s + {margin_s}s margin does not fit the container's "
            f"{stop_grace_s}s stop grace -- the SIGKILL would land mid-drain; lower SERVE_GRACEFUL_S or raise "
            "stop_grace_period (and SERVE_STOP_GRACE_S beside it)"
        )


class StopBudget(Domain):
    """SERVE_GRACEFUL_S · SERVE_STOP_GRACE_S · SERVE_STOP_MARGIN_S. Set per service by its deployment."""

    domain = "serve"
    graceful_s: float = knob(
        8.0,
        cls=K.TOPOLOGY,
        env="SERVE_GRACEFUL_S",
        unit="s",
        doc="Seconds a stopping server may spend finishing in-flight requests before it drops them.",
    )
    stop_grace_s: float = knob(
        10.0,
        cls=K.TOPOLOGY,
        env="SERVE_STOP_GRACE_S",
        unit="s",
        doc="The container's stop grace (docker's default 10s), set beside its stop_grace_period.",
    )
    margin_s: float = knob(
        1.0,
        cls=K.TOPOLOGY,
        env="SERVE_STOP_MARGIN_S",
        unit="s",
        doc="Seconds kept between the end of the graceful wait and the container's SIGKILL.",
    )

    @model_validator(mode="after")
    def _fits(self) -> Self:
        check_stop_budget(self.graceful_s, self.stop_grace_s, self.margin_s)
        return self


class QuietServer(uvicorn.Server):
    """uvicorn without its own signal capture: the caller's term guard is the one owner."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def build_server(app: Any, *, budget: StopBudget | None = None, **uvicorn_kw: Any) -> QuietServer:
    """A `QuietServer` for `app`. `timeout_graceful_shutdown` defaults to the budget's graceful wait; an
    explicit one is held to the same budget (ValueError when it does not fit)."""
    budget = budget if budget is not None else StopBudget()
    graceful = uvicorn_kw.setdefault("timeout_graceful_shutdown", budget.graceful_s)
    check_stop_budget(float(graceful), budget.stop_grace_s, budget.margin_s)
    return QuietServer(uvicorn.Config(app, **uvicorn_kw))


async def _serve_contained(server: uvicorn.Server) -> SystemExit | None:
    """`server.serve()`, its SystemExit RETURNED. uvicorn calls `sys.exit()` inside `serve()` on a
    startup failure (a lifespan that refused, a port it could not bind); raised inside a Task, a
    SystemExit escapes the event loop itself rather than the task awaiting it, so the caller's own
    cleanup (a unit of work closed as failed) never runs on the loop."""
    try:
        await server.serve()
    except SystemExit as exc:
        return exc
    return None


async def serve_until_cancelled(server: uvicorn.Server) -> None:
    """Await `server.serve()`; a cancel of THIS task becomes uvicorn's graceful shutdown first.

    Raises:
        SystemExit: uvicorn's own exit code when it exited during startup, else STARTUP_FAILURE when
            the server never started (uvicorn.run's contract) -- raised in THIS task, never past it.
        asyncio.CancelledError: after the graceful shutdown, when the run was cancelled.
    """
    serving = asyncio.ensure_future(_serve_contained(server))
    try:
        exited = await asyncio.shield(serving)
    except asyncio.CancelledError:
        server.should_exit = True
        await serving
        raise
    if exited is not None:
        raise exited
    if not server.started:
        raise SystemExit(STARTUP_FAILURE)
