"""The READ side of the research mirror: the research stack's SQLite stores, opened read-only.

`mode=ro` on every connection is THE protection for the system of record. The mount cannot be
`:ro` because these are WAL databases and reading one maps its -shm sidecar, which a read-only
filesystem forbids (it failed intermittently: one run synced 21,407 events and then lost score_log
once ingest materialised the sidecar between two reads). Do NOT "improve" this to `immutable=1`:
the files are actively written, and immutable tells SQLite to skip WAL recovery entirely, which
returns silently stale or torn reads rather than an error.

Identifiers come from `domain.mirror_specs.SPECS` (a fixed tuple in this package), never from input, and are
checked plain names (`_q`); the watermark is a bind (`_bind`).
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from content_data.research.domain.mirror_specs import MirrorSpec, wm_key

#: Seconds a read waits on a writer's lock before raising (SQLite `timeout`).
BUSY_TIMEOUT_S = 20


def source_path(data_dir: str, spec: MirrorSpec) -> Path:
    return Path(data_dir) / spec.sqlite_file


_IDENT = re.compile(r"[a-z_][a-z0-9_]*")


def _q(name: str) -> str:
    """A BARE identifier, checked. Not double-quoted: SQLite reads a double-quoted name that matches
    no column as a STRING LITERAL (its DQS quirk), so a column renamed in the source would mirror
    the literal text of its old name into every row instead of failing "no such column"."""
    if not _IDENT.fullmatch(name):
        raise ValueError(f"not a plain SQLite identifier: {name!r}")
    return name


def _bind(watermark: str) -> int | float | str:
    """The watermark as the source compares it. It round-trips through TEXT (sync_state), and SQLite
    orders every INTEGER below every TEXT unless the column's affinity converts the bind -- so an id
    watermark is bound as a number, an ISO timestamp as text, whatever the column declared."""
    try:
        return int(watermark)
    except ValueError:
        kind, value = wm_key(watermark)
        return value if kind == 0 else watermark


def read_rows(path: Path, spec: MirrorSpec, watermark: str | None, batch: int) -> list[dict[str, Any]]:
    """The rows this cycle copies: the next `batch` past the watermark in watermark mode (ordered by
    it), every row in full mode or on the first watermark run."""
    cols = ", ".join(_q(c) for c in spec.source_columns)
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_S)
    try:
        if spec.watermark_col and watermark is not None:
            wm = _q(spec.watermark_col)
            stmt = f"SELECT {cols} FROM {_q(spec.source_table)} WHERE {wm} > ? ORDER BY {wm} LIMIT ?"
            params: tuple[Any, ...] = (_bind(watermark), int(batch))
        else:
            stmt = f"SELECT {cols} FROM {_q(spec.source_table)}"
            params = ()
        return [dict(zip(spec.source_columns, r, strict=True)) for r in conn.execute(stmt, params).fetchall()]
    finally:
        conn.close()
