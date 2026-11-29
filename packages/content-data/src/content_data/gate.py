"""Absence: the third state beside "empty" and "unknown", and the gated read every content consumer shares.

A content source can be switched off, or stale by its own cadence. A consumer that reads it then
must see ABSENT, with the reason, never an empty list: an empty list narrates a dead feed as a
quiet one. Every consumer sees one of three answers -- ok (the read), absent (`absent(reason)`),
or unknown -- and unknown reads as absent, because the gate it asks fails closed.

THE RULE IS NOT HERE. Whether a source's input is absent is `platform_kit.lanes.gate.SourceGate`'s
`input_absent(session, source_id)` (switched off, no readable rows, past its own limit on its own
clock, or the probe unreadable), bound by the host to its own switch table and probe. This module
is what a content pack and its consumers build on it, so the shape of "absent" and the gated read
exist once:

    rows = await gated(GATE, session, "feed_id", lambda: repo.recent(limit=20))
    if is_absent(rows): note = absent_prose(rows["reason"], schemas=HOST_SCHEMAS)

`absent(reason)` is a plain dict (`{"absent": True, "reason": ...}`), so it crosses a JSON wire and a
tool result unchanged. `absent_prose` strips `schema.table` tokens from a reason before it becomes
operator-facing text (a prompt, a headline); the host names its schemas, the library knows none.
Standard library only.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

__all__ = ["InputGate", "absent", "absent_notes", "absent_prose", "gated", "is_absent"]

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


@runtime_checkable
class InputGate(Protocol):
    """What `gated` asks: `platform_kit.lanes.gate.SourceGate` conforms as it stands."""

    async def input_absent(self, session: Any, source_id: str) -> str | None: ...


def absent(reason: str) -> dict[str, Any]:
    """The ABSENT marker a provider returns instead of a read. A reason is required: an absence
    nobody can explain is an unknown, and the caller should say so in the reason."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("absent() needs a reason")
    return {"absent": True, "reason": reason}


def is_absent(x: object) -> bool:
    """True for an `absent(...)` marker; False for a read (an empty list included)."""
    return isinstance(x, dict) and x.get("absent") is True


def absent_prose(reason: str, *, schemas: Iterable[str], placeholder: str = "the feed") -> str:
    """`reason` with every `<schema>.<table>` token of `schemas` replaced by `placeholder`. A schema
    is a plain identifier, or a regex for a family of them (`raw_[a-z_]+`)."""
    names = [s if _IDENT.match(s) else f"(?:{s})" for s in schemas]
    if not names:
        return reason
    return re.sub(rf"\b(?:{'|'.join(names)})\.[a-z_0-9]+\b", placeholder, reason)


async def gated[T](
    gate: InputGate, session: Any, source_id: str, read: Callable[[], Awaitable[T]]
) -> T | dict[str, Any]:
    """`read()`, or `absent(reason)` without calling it when `source_id`'s input is absent. Read the
    gate BEFORE writing in the same transaction: a gate that could not read its switch rolls the
    session back (SourceGate's constraint, and it is transitive)."""
    why = await gate.input_absent(session, source_id)
    return absent(why) if why else await read()


async def absent_notes(
    gate: InputGate, session: Any, source_ids: Iterable[str], *, schemas: Iterable[str]
) -> dict[str, str]:
    """Per source whose input is absent, its reason as prose (`absent_prose`); present sources are
    left out. The note an agent tool or a digest shows instead of a silent omission."""
    kept = tuple(schemas)
    out: dict[str, str] = {}
    for sid in source_ids:
        why = await gate.input_absent(session, sid)
        if why:
            out[sid] = absent_prose(why, schemas=kept)
    return out
