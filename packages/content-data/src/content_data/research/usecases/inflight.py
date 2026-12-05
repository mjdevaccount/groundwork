"""inflight -- a research loop's live-request registry: remote OBSERVE and CANCEL.

A cancel sets the record's flag (checked at each `tick`) and also cancels the request's task, so a
request parked inside a model call stops there instead of at its next round. Process-local: a
restart forgets every record.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from dataclasses import dataclass, field
from typing import Any

PROMPT_CHARS = 400


@dataclass
class Record:
    id: int
    model: str
    client: str
    prompt: str
    started: float = field(default_factory=time.time)
    state: str = "starting"
    round: int = 0
    cancel: bool = False
    task: asyncio.Task[Any] | None = None

    def tick(self, state: str, rnd: int | None = None) -> None:
        """Update the live state shown at /inflight."""
        self.state = state
        if rnd is not None:
            self.round = rnd

    def snapshot(self, now: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "model": self.model,
            "client": self.client,
            "prompt": self.prompt,
            "state": self.state,
            "round": self.round,
            "elapsed_s": round(now - self.started, 1),
            "cancel": self.cancel,
        }


class Inflight:
    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self._live: dict[int, Record] = {}

    def register(self, model: str, client: str, messages: list[dict[str, Any]]) -> Record:
        last_user = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"), "")
        rec = Record(id=next(self._ids), model=model, client=client, prompt=last_user[:PROMPT_CHARS])
        self._live[rec.id] = rec
        return rec

    def unregister(self, rid: int) -> None:
        self._live.pop(rid, None)

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.time()
        return [r.snapshot(now) for r in sorted(self._live.values(), key=lambda r: r.started)]

    def cancel(self, rid: int | None) -> bool:
        """Flag `rid` cancelled and cancel its task; False when no such request is live."""
        rec = self._live.get(rid) if rid is not None else None
        if rec is None:
            return False
        rec.cancel = True
        if rec.task is not None:
            rec.task.cancel()
        return True
