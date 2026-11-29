"""Test doubles for content-data's own suite: a recording report sink."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

from content_data import observe


class RecordingSink:
    """A WorkSink that keeps what the core reported, the way a host's unit of work would."""

    def __init__(self) -> None:
        self.attrs: dict[str, Any] = {}

    def degraded(self, reason: str) -> bool:
        self.attrs["degraded"] = True
        self.attrs.setdefault("degraded_reasons", []).append(reason)
        return True

    def note(self, **attrs: Any) -> bool:
        self.attrs.update(attrs)
        return True

    @property
    def marks(self) -> list[str]:
        """Every degraded reason reported, in order (empty when nothing degraded)."""
        return list(self.attrs.get("degraded_reasons", []))


@contextlib.contextmanager
def sink() -> Iterator[RecordingSink]:
    """Install a RecordingSink for the block; restore whatever was installed before."""
    s = RecordingSink()
    prev = observe.install(s)
    try:
        yield s
    finally:
        observe.install(prev)
