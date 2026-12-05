"""What fails silently, where it lands, and what watches it from OUTSIDE: the three-column table as data
(standard library).

A system with several registries (producers, panels, daemons, scheduled routes, alert rules) has each
column somewhere and the JOIN nowhere, so "is this watched?" is answered by a person reading five files,
and a surface that fails open and is never checked looks exactly like one that works. This module is
that join. The consumer DERIVES the rows (by AST, by registry, however it finds its surfaces) and
supplies the watcher layers; this module attaches them, counts what is unwatched, and checks every
watcher reference against the pool it names.

    Surface                       one row: id "<kind>:<name>", kind, fails_silently, lands, watched_by, source
    dedupe(rows)                  first row per id wins, order kept
    attach(rows, layers=, kind_wide=, via=)
                                  watched_by = every layer's entry for the id, then the kind-wide
                                  watchers, then (via) the watchers of the rows this one feeds; deduped
    unwatched(rows) / unwatched_by_kind(rows, kinds)
    stale_keys(keys, rows)        declared watcher keys that no derived row carries (a retired surface)
    in_pool(name, pool)           exact, or a `<prefix>-*` template entry
    bad_refs(rows, pools)         every watcher that is not `<scheme>:<name>` with a known scheme, or
                                  names nothing in its scheme's pool

A watcher watches FAILURE, not silence: a route that answers 200 doing nothing is its producer row's
question. An EMPTY pool passes every reference, so a caller must refuse an empty pool before calling
`bad_refs` (a vendored list that failed to load is "could not look", never "all fine").
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = [
    "Surface",
    "attach",
    "bad_refs",
    "dedupe",
    "in_pool",
    "stale_keys",
    "unwatched",
    "unwatched_by_kind",
]

#: `<scheme>:<name>`: a lower-case scheme; a name that starts alphanumeric and holds only `[A-Za-z0-9_.-]`.
_REF = re.compile(r"^([a-z][a-z0-9_]*):([A-Za-z0-9][A-Za-z0-9_.-]*)$")


class Surface(NamedTuple):
    id: str  # "<kind>:<name>"
    kind: str
    fails_silently: str  # (a) how it fails without anyone hearing
    lands: str  # (b) where that failure lands
    watched_by: tuple[str, ...]  # (c) "<scheme>:<name>" refs; empty = UNWATCHED
    source: str  # where the row was derived from


def dedupe(rows: Iterable[Surface]) -> list[Surface]:
    """One row per id, the first seen; order kept."""
    seen: set[str] = set()
    out: list[Surface] = []
    for r in rows:
        if r.id not in seen:
            seen.add(r.id)
            out.append(r)
    return out


def attach(
    rows: Iterable[Surface],
    *,
    layers: Sequence[Mapping[str, tuple[str, ...]]] = (),
    kind_wide: Mapping[str, tuple[str, ...]] | None = None,
    via: Mapping[str, tuple[str, ...]] | None = None,
) -> list[Surface]:
    """Each row with its watchers: its own `watched_by`, then every layer's entry for its id in order,
    then `kind_wide[kind]` (a kind whose failure lands in ONE shared spot whatever the row). `via` maps
    an id to the ids it FEEDS (a lane to its producer, say): their watchers are appended, so a row is
    watched when what it feeds is. Watchers are deduped, first occurrence kept."""
    kind_wide = kind_wide or {}
    base = [
        r._replace(
            watched_by=r.watched_by + tuple(w for lay in layers for w in lay.get(r.id, ())) + kind_wide.get(r.kind, ())
        )
        for r in rows
    ]
    by_id = {r.id: r for r in base}
    fed = via or {}
    return [
        r._replace(
            watched_by=tuple(
                dict.fromkeys(
                    r.watched_by + tuple(w for p in fed.get(r.id, ()) if p in by_id for w in by_id[p].watched_by)
                )
            )
        )
        for r in base
    ]


def unwatched(rows: Iterable[Surface]) -> list[Surface]:
    return [r for r in rows if not r.watched_by]


def unwatched_by_kind(rows: Iterable[Surface], kinds: Iterable[str]) -> dict[str, int]:
    """Unwatched count per kind, every declared kind present (0 is a measurement). A row of a kind not
    declared raises: a series nobody declared is a series nobody reads."""
    out = dict.fromkeys(kinds, 0)
    for r in unwatched(rows):
        if r.kind not in out:
            raise ValueError(f"unwatched_by_kind: row {r.id!r} has undeclared kind {r.kind!r}")
        out[r.kind] += 1
    return out


def stale_keys(keys: Iterable[str], rows: Iterable[Surface]) -> list[str]:
    """Declared watcher keys no row carries, sorted: a watcher declared for a surface that is gone."""
    ids = {r.id for r in rows}
    return sorted(k for k in keys if k not in ids)


def in_pool(name: str, pool: frozenset[str]) -> bool:
    """Exact match, or a TEMPLATE entry `<prefix>-*` (one check per label, say). The prefix must end at
    a `-`, so `notify-*` never admits `notifyx` nor a bare `notify-`; a bare `*` admits nothing."""
    if name in pool:
        return True
    return any(p.endswith("-*") and len(p) > 2 and name.startswith(p[:-1]) and len(name) > len(p) - 1 for p in pool)


def bad_refs(rows: Iterable[Surface], pools: Mapping[str, tuple[frozenset[str], str]]) -> list[str]:
    """One finding per watcher that is not `<scheme>:<name>` with a scheme in `pools`, or whose name is
    not in that scheme's pool. `pools` maps scheme -> (names, where the names come from, for the line)."""
    grammar = " | ".join(f"{s}:<name>" for s in sorted(pools))
    out: list[str] = []
    for r in rows:
        for ref in r.watched_by:
            m = _REF.match(ref)
            if not m or m.group(1) not in pools:
                out.append(f"{r.id}: watcher {ref!r} is not {grammar}")
                continue
            scheme, name = m.groups()
            pool, where = pools[scheme]
            if not in_pool(name, pool):
                out.append(f"{r.id}: {scheme} {name!r} is not in {where} -- renamed, deleted, or never existed")
    return out
