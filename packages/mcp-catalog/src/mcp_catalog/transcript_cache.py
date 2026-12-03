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
  never silently trusted; an entry that does not decode is a miss (the file is read again).
* Each entry is stored as compressed JSON (`FORMAT`): a month of transcripts reduces to ~230 MB of
  plain JSON, most of it the same served-tool lists repeated, and a plain cache costs ~900 MB of
  memory to load (2026-12-03). Entries are decoded only when hit.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import tempfile
import zlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pathlib

#: How an entry is stored; a cache in another format is discarded like one of another version.
FORMAT = "zlib-json/1"


def _encode(data: object) -> str:
    return base64.b64encode(zlib.compress(json.dumps(data, separators=(",", ":")).encode("utf-8"))).decode("ascii")


def _decode(blob: object) -> Any | None:
    if not isinstance(blob, str):
        return None
    try:
        return json.loads(zlib.decompress(base64.b64decode(blob, validate=True)))
    except (binascii.Error, zlib.error, ValueError):
        return None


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
    `new` (no file yet), `reset (...)` (unreadable, corrupt, or another version) or, after `save`,
    `save failed (...)`.
    """

    def __init__(self, path: pathlib.Path | None, version: object) -> None:
        self.path: pathlib.Path | None = path
        self.version: object = version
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
        if (
            not isinstance(doc, dict)
            or doc.get("version") != self.version
            or doc.get("format") != FORMAT
            or not isinstance(doc.get("files"), dict)
        ):
            return {}, "reset (another version)"
        return dict(doc["files"]), None

    def get(self, path: pathlib.Path, st: os.stat_result) -> Any | None:
        """The cached extract of `path` when its size and mtime_ns still match and it decodes, else None."""
        hit = self._old.get(str(path))
        if not (isinstance(hit, dict) and hit.get("size") == st.st_size and hit.get("mtime_ns") == st.st_mtime_ns):
            return None
        data = _decode(hit.get("z"))
        if data is not None:
            self._used[str(path)] = hit
        return data

    def put(self, path: pathlib.Path, st: os.stat_result, data: object) -> None:
        """Record what was extracted from `path` at stat `st`."""
        self._used[str(path)] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "z": _encode(data)}

    def save(self) -> None:
        """Write the entries used this run (atomically); a no-op without a path.

        A write that fails with an OS error (on Windows, `os.replace` refuses while another run
        holds the cache open) sets `note` to `save failed (...)` and returns: the scan being cached
        is complete either way, and the next run reads those files again. No temp file is left.
        """
        if self.path is None:
            return
        tmp: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                json.dump({"version": self.version, "format": FORMAT, "files": self._used}, fh, separators=(",", ":"))
            os.replace(tmp, self.path)
        except BaseException as exc:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            if not isinstance(exc, OSError):
                raise
            self.note = f"save failed ({type(exc).__name__})"
