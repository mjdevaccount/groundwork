"""The port content asks its host through, and the binding every port rides.

Where content needs an answer only the host has, it asks a Protocol, and the host binds an
implementation at each COMPOSITION ROOT (every process that runs content code). Content never
imports an implementation and never looks one up by string.

  RunLedger  -- an append-only experiment-provenance ledger. The CORE port.

A domain extends `Ports` with its own ports and binds the subclass; the core binding holds
whatever `Ports` the root bound.

Value types only cross, and `None` is UNKNOWN, passed through, never zero-filled. Unbound RAISES
(`PortsUnbound`): there is no null default in production code, so a process that forgot to bind
fails loudly. A host is expected to count every call per port, method and outcome.

Zero I/O here: this file is a seam (stdlib only).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class RunLedger(Protocol):
    async def append(
        self,
        session: Any,
        *,
        kind: str,
        params: Mapping[str, Any],
        metrics: Mapping[str, Any],
        notes: str | None = None,
    ) -> Mapping[str, Any]:
        """Append one run row in the CALLER's transaction (the caller commits) -> the row as written."""
        ...

    async def recent(self, session: Any, *, kind: str, limit: int = 20) -> Sequence[Mapping[str, Any]]:
        """The newest rows of one kind, newest first."""
        ...

    async def latest_with_verdict(
        self, session: Any, *, kind: str, verdicts: Sequence[str], embed_model: str | None = None
    ) -> Mapping[str, Any] | None:
        """The newest row of one kind whose metrics.verdict is one of `verdicts` (a gate's decisive
        read), optionally narrowed to params.embed_model."""
        ...


@dataclass(frozen=True, slots=True)
class Ports:
    """The core's ports. A domain subclasses it with its own and binds that."""

    runs: RunLedger


class PortsUnbound(RuntimeError):
    """A content path ran in a process whose composition root never called `bind()`."""


class PortsAlreadyBound(RuntimeError):
    """A second `bind()` with a DIFFERENT object: two roots disagree about the implementation."""


_BOUND: Ports | None = None


def bind(p: Ports) -> None:
    """Bind once per process. The same object again is a no-op; a different one raises."""
    global _BOUND
    if _BOUND is not None and _BOUND is not p:
        raise PortsAlreadyBound("content ports are already bound to a different Ports object")
    _BOUND = p


def ports() -> Ports:
    if _BOUND is None:
        raise PortsUnbound(
            "content ports are not bound in this process: its composition root must "
            "call content_data.ports.bind() at boot"
        )
    return _BOUND


def is_bound() -> bool:
    return _BOUND is not None


def _swap(p: Ports | None) -> Ports | None:
    """Replace the binding, returning the previous one. For testing kits (`content_data.testing`) only."""
    global _BOUND
    prev, _BOUND = _BOUND, p
    return prev


__all__ = [
    "Ports",
    "PortsAlreadyBound",
    "PortsUnbound",
    "RunLedger",
    "bind",
    "is_bound",
    "ports",
]
