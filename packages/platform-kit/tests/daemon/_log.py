"""One recording logger for the daemon loop tests: every level lands in `rows` as (event, fields)."""

from __future__ import annotations

from typing import Any


class RecordingLog:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, /, **kw: Any) -> None:
        self.rows.append((event, kw))

    warning = info
    error = info
