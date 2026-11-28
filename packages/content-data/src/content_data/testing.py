"""In-memory fakes for the content CORE port, shipped with the package.

`FakeRuns` (a RunLedger in a list) and `unbound()` (no binding for the block). A domain's own
ports ship their fakes beside them. Production code never imports this module: there is no null
default -- an unbound content path raises PortsUnbound. The conformance
kit a domain's CI runs over its own registry is re-exported here (`content_data.conformance`).
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from content_data.conformance import assert_conformant, conformance
from content_data.ports import _swap


class FakeRuns:
    """RunLedger in a list, newest last."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._ids = itertools.count(1)

    async def append(
        self,
        session: Any,
        *,
        kind: str,
        params: Mapping[str, Any],
        metrics: Mapping[str, Any],
        notes: str | None = None,
    ) -> Mapping[str, Any]:
        row = {
            "id": next(self._ids),
            "run_kind": kind,
            "params": dict(params),
            "metrics": dict(metrics),
            "notes": notes,
        }
        self.rows.append(row)
        return row

    async def recent(self, session: Any, *, kind: str, limit: int = 20) -> Sequence[Mapping[str, Any]]:
        return [r for r in reversed(self.rows) if r["run_kind"] == kind][:limit]

    async def latest_with_verdict(
        self, session: Any, *, kind: str, verdicts: Sequence[str], embed_model: str | None = None
    ) -> Mapping[str, Any] | None:
        return next(
            (
                r
                for r in reversed(self.rows)
                if r["run_kind"] == kind
                and r["metrics"].get("verdict") in verdicts
                and (embed_model is None or r["params"].get("embed_model") == embed_model)
            ),
            None,
        )


@contextlib.contextmanager
def unbound() -> Iterator[None]:
    """No binding for the block (the PortsUnbound tests); restore after."""
    prev = _swap(None)
    try:
        yield
    finally:
        _swap(prev)


__all__ = ["FakeRuns", "assert_conformant", "conformance", "unbound"]
