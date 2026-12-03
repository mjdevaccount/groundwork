"""The transcript walk and the per-file result cache the scanners share.

A Claude Code transcript (`~/.claude/projects/**/*.jsonl`) only ever GROWS, and a scanner's result
for one file depends on that file alone -- so a file whose (size, mtime_ns) is unchanged need never
be read again. `FileCache` keeps one entry per file: what a scanner extracted from it, stamped with
the stat it was read at. Both `usage_scan` and `toolsearch_scan` use it (a full re-read of a month
of transcripts is minutes, and the weekly audit runs at the scheduler's low I/O priority).

Rules:

* An entry is trusted only when its size AND mtime_ns match the file now; any mismatch re-reads.
* A cache of another `version` is discarded, never read: a scanner bumps its version whenever the
  meaning of what it stores changes (and folds in any argument that changes the extract).
* `save` writes only the entries USED this run (read or hit), so a file that left the window leaves
  the cache, and the cache stays the size of the window. The write is atomic (temp file + replace).
* An unreadable or corrupt cache is a `reset (...)` note and an empty cache -- never a crash, and
  never silently trusted.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pathlib


def due_files(projects: pathlib.Path, since: float) -> list[tuple[pathlib.Path, os.stat_result]]:
    """Every `*.jsonl` under `projects` modified at or after `since` (epoch s), newest first."""
    due: list[tuple[pathlib.Path, os.stat_result]] = []
    for path in projects.rglob("*.jsonl"):
        try:
            st = path.stat()
        except OSError:  # pragma: no cover - a file removed mid-walk
            continue
        if st.st_mtime >= since:
            due.append((path, st))
    due.sort(key=lambda x: (-x[1].st_mtime, str(x[0])))
    return due


class FileCache:
    """Per-file extracts keyed by path and stamped with (size, mtime_ns); `path` None caches nothing.

    `note` is None when the cache was read as found, else what happened to it: `none` (no path),
    `new` (no file yet) or `reset (...)` (unreadable, corrupt, or another version).
    """

    def __init__(self, path: pathlib.Path | None, version: object) -> None:
        self.path, self.version = path, version
        self._old: dict[str, Any] = {}
        self._used: dict[str, Any] = {}
        self.note: str | None = "none"
        if path is not None:
            self._old, self.note = self._load(path)

    def _load(self, path: pathlib.Path) -> tuple[dict[str, Any], str | None]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, "new"
        except (OSError, ValueError) as exc:
            return {}, f"reset ({type(exc).__name__})"
        if not isinstance(doc, dict) or doc.get("version") != self.version or not isinstance(doc.get("files"), dict):
            return {}, "reset (another version)"
        return dict(doc["files"]), None

    def get(self, path: pathlib.Path, st: os.stat_result) -> Any | None:
        """The cached extract of `path` when its size and mtime_ns still match, else None."""
        hit = self._old.get(str(path))
        if isinstance(hit, dict) and hit.get("size") == st.st_size and hit.get("mtime_ns") == st.st_mtime_ns:
            self._used[str(path)] = hit
            return hit.get("data")
        return None

    def put(self, path: pathlib.Path, st: os.stat_result, data: object) -> None:
        """Record what was extracted from `path` at stat `st`."""
        self._used[str(path)] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "data": data}

    def save(self) -> None:
        """Write the entries used this run (atomically); a no-op without a path."""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                json.dump({"version": self.version, "files": self._used}, fh, separators=(",", ":"))
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
