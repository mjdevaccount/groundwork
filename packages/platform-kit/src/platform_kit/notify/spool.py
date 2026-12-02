"""The spool contract: the files a push lands in when it does not post now. STDLIB ONLY.

A push that cannot or should not post this minute is not dropped: it is written where a separate
sender (often a shell script on the host, under a bare interpreter) picks it up later. Every writer
and every reader of these files must agree byte for byte, so the formats are THIS module's
documented contract, and `read_msg` is the reference reader the writers are tested against.

Files, under the consumer's state directory (the sub-paths are the policy's, `notify.policy`):

``<deferred_dir>/<ns>.msg`` (night spool, re-sent by a morning flush) and
``<undelivered_dir>/<ns>.msg`` (network-down spool, re-sent by a drain)
    UTF-8 text. Header lines, one each, then the body (which may span lines)::

        title        one line, ASCII (header_safe), the push's title
        priority     the push service's priority, "1".."5"
        tags         comma-separated, ASCII, may be empty
        fired        HH:MM in the policy's night zone, when the push FIRED (the re-send says so)
        topic        ONLY in the undelivered spool: the topic it was bound for
        body...

    `<ns>` is `time.time_ns()`, so a directory listing sorts in firing order. A file is written
    to `.<ns>.tmp` and renamed: a reader globbing ``*.msg`` never sees half a file.

``<digest_file>``
    One appended line per digest entry: ``HH:MM <title> <EM DASH> <first body line, cut at 160>``,
    the separator U+2014 with a space either side -- the shell writer's own bytes, so a digest
    holds one shape whoever wrote the line.

the send ledger, ``<ledger_dir>/<UTC YYYYMMDD>/<publisher>``
    One line per ACCEPTED push: ``HH:MM:SS <priority>`` (UTC). Counted by `NtfyPolicy.sent_today`.
    The day directory is made mode 1777, so a writer under another uid can still add its file.

Every writer here returns False (or None) on an OSError and never raises: a spool that cannot be
written is the caller's cue to post immediately -- a lost page is worse than a noisy one.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from pathlib import Path

    from .policy import NtfyPolicy

#: Header lines before the body: the night spool, and the undelivered spool (which adds the topic).
DEFERRED_HEADERS: Final = 4
UNDELIVERED_HEADERS: Final = 5
#: Between title and body in a digest line: an EM DASH with a space either side (U+2014).
DIGEST_SEP: Final = f" {chr(0x2014)} "
#: How much of the body's first line a digest entry keeps.
DIGEST_BODY_CHARS: Final = 160

# HTTP header values are ASCII: httpx (and curl -H) refuse anything else rather than degrade. The
# punctuation an operator's titles actually carry is transliterated; the rest is dropped. Built with
# chr() so this source stays ASCII.
_HEADER_TRANSLIT: Final = {
    chr(0x00B7): "-",  # MIDDLE DOT
    chr(0x2014): "-",  # EM DASH
    chr(0x2013): "-",  # EN DASH
    chr(0x2192): "->",  # RIGHTWARDS ARROW
    chr(0x2018): "'",
    chr(0x2019): "'",
    chr(0x201C): '"',
    chr(0x201D): '"',
    chr(0x2026): "...",  # HORIZONTAL ELLIPSIS
    chr(0x00A0): " ",  # NO-BREAK SPACE
}


def header_safe(value: str, *, fallback: str = "notice") -> str:
    """An ASCII-only rendering of `value`, safe as an HTTP header and as a spool header line.

    Transliterates common punctuation, then DROPS anything still non-ASCII rather than raising: a
    push that arrives with a hyphen where a dash was meant is a rounding error, one that never
    leaves the process is an outage. A value that was entirely non-ASCII becomes `fallback` -- an
    empty Title header is a push that arrives anonymous.
    """
    for bad, good in _HEADER_TRANSLIT.items():
        value = value.replace(bad, good)
    out = value.encode("ascii", "ignore").decode("ascii").strip()
    return out or fallback


@dataclass(frozen=True)
class SpooledPush:
    """One spooled push. `topic` is None in the night spool (the flush sends to its own topic)."""

    title: str
    priority: str
    tags: str
    fired: str
    body: str
    topic: str | None = None


def render_msg(push: SpooledPush) -> str:
    """The file text for `push`: the header lines (title and tags made header-safe, the title on
    one line), then the body."""
    title = header_safe(push.title.replace("\n", " "))
    tags = header_safe(push.tags) if push.tags else ""
    head = [title, push.priority, tags, push.fired]
    if push.topic is not None:
        head.append(push.topic)
    return "\n".join([*head, push.body])


def write_msg(d: Path, push: SpooledPush) -> bool:
    """Write `push` into spool directory `d` (created if missing). False, never raises, on OSError."""
    try:
        d.mkdir(exist_ok=True)
        name = str(time.time_ns())
        tmp = d / f".{name}.tmp"
        tmp.write_text(render_msg(push), encoding="utf-8")
        os.replace(tmp, d / f"{name}.msg")
    except OSError:
        return False
    return True


def read_msg(path: Path, *, with_topic: bool) -> SpooledPush:
    """The reference reader: parse one ``.msg`` file. `with_topic` = the undelivered spool's format.
    ValueError when the file has fewer header lines than the format needs."""
    n = UNDELIVERED_HEADERS if with_topic else DEFERRED_HEADERS
    parts = path.read_text(encoding="utf-8").split("\n", n)
    if len(parts) < n:
        raise ValueError(f"{path.name}: {len(parts)} lines, the format needs {n} header lines")
    body = parts[n] if len(parts) > n else ""
    return SpooledPush(
        title=parts[0],
        priority=parts[1],
        tags=parts[2],
        fired=parts[3],
        body=body,
        topic=parts[4] if with_topic else None,
    )


def append_digest(f: Path, *, fired: str, title: str, body: str) -> bool:
    """Append one digest line to `f` (its directory created if missing). False on OSError."""
    first = body.splitlines()[0][:DIGEST_BODY_CHARS] if body else ""
    try:
        f.parent.mkdir(exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"{fired} {title}{DIGEST_SEP}{first}\n")
    except OSError:
        return False
    return True


def ledger_count(state_dir: Path, policy: NtfyPolicy, publisher: str, utc: dt.datetime) -> int | None:
    """Accepted pushes by `publisher` on `utc`'s UTC day. 0 = no ledger file yet; None = the file
    exists but could not be read (BLIND IS NOT ZERO -- the caller decides what blind means)."""
    f = state_dir / policy.ledger_rel(publisher, utc)
    try:
        if not f.exists():
            return 0
        with f.open(encoding="ascii", errors="replace") as fh:
            return sum(1 for ln in fh if ln.strip())
    except OSError:
        return None


def ledger_add(state_dir: Path, policy: NtfyPolicy, publisher: str, priority: str, utc: dt.datetime) -> bool:
    """Add one accepted push to `publisher`'s ledger file. False, never raises, on OSError."""
    f = state_dir / policy.ledger_rel(publisher, utc)
    try:
        if not f.parent.is_dir():
            f.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                f.parent.chmod(0o1777)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(f"{utc.astimezone(dt.UTC):%H:%M:%S} {priority}\n")
    except OSError:
        return False
    return True
