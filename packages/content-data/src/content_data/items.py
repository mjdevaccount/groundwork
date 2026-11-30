"""items -- a pack's read of its STORED items, declared as data (content 1.13).

A source kind says how a raw record becomes a `ContentItem`; it does not say where the host finds
the items a pack has already stored. Before this kind, the host's item read was a constant naming
one source and a call into that one pack's repository, so a second pack's items could be declared,
normalized and filtered and still never be served.

A pack contributes each reader as kind `content_item_reader`:

    ItemReader(name, sources, items)
        name     the contribution's key (`provides.content_item_reader`), a slug
        sources  the source ids (content.yaml `id`) whose stored items it reads, one or more: no
                 other reader may claim one of them, so a source has exactly one reader
        items    `items(source, *, subject, limit, ports) -> Sequence[ItemRow]`, newest first, at
                 most `limit`. `subject` (an upper-cased entity key, or None for every item) narrows
                 the read. `ports` is the host's (a session); a reader never writes, never commits

`check` holds each contribution to `reader_errors` and its key's name, then the set of them to
`reader_errors_across`: one source claimed by two readers is a refusal at boot. `reader_for` is the
host's lookup: the reader that owns a source, or None (the host answers an unknown source as
unknown, never as empty).

What this kind does NOT carry yet, on purpose (each enters as a defaulted field appended in the
minor whose adoption step first uses it): paging past `limit`, a body or summary on the row, and a
per-item rights label (the host reads rights off the source's declared data class).

Pure: no SQL, no clock, no I/O (the reader's own `items` does the I/O, through the host's ports).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

__all__ = [
    "ITEM_READER",
    "ItemReader",
    "ItemRow",
    "reader_errors",
    "reader_errors_across",
    "reader_for",
    "sources_read",
]

#: the contribution kind
ITEM_READER = "content_item_reader"

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,59}$")
_SOURCE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


@dataclass(frozen=True)
class ItemRow:
    """One stored item as a reader hands it over: its id in the pack's store, when it was received
    (timezone-aware), and its title (None when the item has none)."""

    item_id: str
    received_at: datetime
    title: str | None = None


@dataclass(frozen=True)
class ItemReader:
    """One stored-item read a pack declares (see the module docstring)."""

    name: str
    sources: tuple[str, ...]
    items: Callable[..., Awaitable[Sequence[ItemRow]]]
    kind: str = ITEM_READER


def reader_errors(r: ItemReader) -> list[str]:
    """Every way `r` breaks the kind on its own; empty when it holds."""
    errors: list[str] = []
    if not (isinstance(r.name, str) and _NAME.match(r.name)):
        errors.append(f"name {r.name!r} is not a slug")
    if not isinstance(r.sources, tuple) or not r.sources:
        errors.append("declares no sources (a tuple of the source ids whose stored items it reads)")
    else:
        bad = [s for s in r.sources if not (isinstance(s, str) and _SOURCE.match(s))]
        if bad:
            errors.append(f"sources {bad!r} are not source ids ([a-z][a-z0-9_]*)")
        if len(set(r.sources)) != len(r.sources):
            errors.append("declares a source twice")
    if not callable(r.items):
        errors.append("items is not callable")
    return errors


def reader_errors_across(readers: Iterable[ItemReader]) -> list[str]:
    """The set of readers held together: empty when no source is claimed by two of them."""
    claimed: dict[str, str] = {}
    errors: list[str] = []
    for r in sorted(readers, key=lambda r: r.name):
        for s in r.sources:
            other = claimed.setdefault(s, r.name)
            if other != r.name:
                errors.append(f"readers {other!r} and {r.name!r} both claim source {s!r}")
    return errors


def _readers(readers: Mapping[str, object] | Iterable[object]) -> list[ItemReader]:
    held = readers.values() if isinstance(readers, Mapping) else readers
    return [r for r in held if isinstance(r, ItemReader)]


def reader_for(readers: Mapping[str, object] | Iterable[object], source: str) -> ItemReader | None:
    """The reader that owns `source`, or None. Unique once `reader_errors_across` holds."""
    for r in _readers(readers):
        if source in r.sources:
            return r
    return None


def sources_read(readers: Mapping[str, object] | Iterable[object]) -> tuple[str, ...]:
    """Every source some reader serves, in declaration order (what a host may answer for)."""
    return tuple(s for r in _readers(readers) for s in r.sources)
