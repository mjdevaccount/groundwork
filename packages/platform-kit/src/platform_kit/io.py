"""Bytes that arrive from outside, bounded; records that leave as JSONL, never raising. Stdlib only.

    check_size(n, limit=, what=)   TooLargeError when `n` is over `limit`, naming `what`
    read_member(archive, name)     a zip member, refused on its DECLARED size and stopped when it
                                   inflates past the limit anyway (the declared size is the sender's claim)
    append_daily(dir, record)      one JSON line in `<dir>/<UTC day>.jsonl`, stamped `received_at`

A zip member's size on the wire says nothing about its size in memory, so both limits exist to make
a wrong or hostile response fail as an ERROR instead of as memory. The defaults are generous; a
caller that knows its files passes its own.

`append_daily` is best-effort by contract: a filesystem error is LOGGED (the caller's logger, or this
module's) and reported by the return value, never raised, so a telemetry sink cannot fail the
request that fed it. The return value is the hook for counting the misses: a write that fails and is
only logged is invisible to anything that does not read logs.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import zipfile

MAX_DOWNLOAD_BYTES = 25_000_000
MAX_MEMBER_BYTES = 100_000_000

_log = logging.getLogger(__name__)


class WarningLog(Protocol):
    """What `append_daily` logs a failed write through: a stdlib `Logger` fits."""

    def warning(self, msg: str, /, *args: Any) -> Any: ...


class TooLargeError(ValueError):
    """The body or archive member is larger than the limit its reader set."""


def check_size(n: int, *, limit: int, what: str) -> None:
    """TooLargeError when `n` bytes is over `limit`; `what` names the thing in the message."""
    if n > limit:
        raise TooLargeError(f"{what} is {n} bytes, over the {limit} byte limit")


def read_member(archive: zipfile.ZipFile, name: str, *, limit: int = MAX_MEMBER_BYTES) -> bytes:
    """`archive.read(name)`, refusing a member whose declared size is over `limit` and stopping one
    that inflates past it anyway."""
    check_size(archive.getinfo(name).file_size, limit=limit, what=f"zip member {name}")
    with archive.open(name) as member:
        data = member.read(limit + 1)
    check_size(len(data), limit=limit, what=f"zip member {name}")
    return data


def append_daily(
    log_dir: str | Path,
    record: dict[str, Any],
    *,
    log: WarningLog | None = None,
    what: str = "record",
    now: datetime | None = None,
) -> bool:
    """Append `{"received_at": <now UTC>, **record}` as one line to `<log_dir>/<UTC day>.jsonl`.

    True when the line was written. An OSError is logged as `"<what> JSONL write failed: <err>"`
    and returns False; it never raises. One clock read stamps both the line and the file it lands
    in, so a record written across UTC midnight cannot carry one day's stamp in the next day's file.
    `now` is a seam for tests (a timezone-aware instant)."""
    try:
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        at = (now or datetime.now(UTC)).astimezone(UTC)
        line = json.dumps({"received_at": at.isoformat(), **record}, ensure_ascii=False)
        with (d / f"{at.strftime('%Y-%m-%d')}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        (log or _log).warning("%s JSONL write failed: %s", what, exc)
        return False
    return True
