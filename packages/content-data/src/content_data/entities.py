"""The ENTITY resolver: what turns a mention into the one entity it names (content contract 1.3).

A pack (or the host's own pack) contributes an `EntityResolver` (kind `content_entity_resolver`)
for one AXIS: the family of things a mention can name (a product, a repository, a place). The
resolver is a pure decision: `resolve(mention, *, context, as_of)` returns the `Entity` the mention
names, or a `Refused` with a reason it DECLARED. Whatever it needs to know (the catalogue, which
names are live) arrives in `context`, read by the host beforehand, so the same mention and context
always give the same answer and two resolver paths can be compared on one read.

    index = EntityIndex(found["content_entity_resolver"].values())     # one resolver per axis
    got = resolve_entity(index, "product", "Widget-9", context={"catalogue": names})
    counts = tally([got, ...])                                          # refusals by name

THE RULES, ONCE:
- **One resolver per axis.** Two resolvers on one axis are refused when the index is built, never
  settled by registration order; `check` refuses it across packs.
- **It never guesses.** A mention it cannot place is a `Refused`, and the reason is one the
  resolver declared in `reasons`, so a host can count every refusal by name and notice a new one.
- **The dispatcher keeps the resolver honest.** `resolve_entity` turns what a resolver must not do
  into a refusal the host counts, and marks the unit degraded: no resolver for the axis
  (`NO_RESOLVER`), a raise (`RESOLVER_ERROR`), a reason it never declared (`UNDECLARED`), or an
  answer that is not an `Entity` on its own axis with a key (`BAD_ANSWER`).
- **A blind comparison is not an equal one.** `parity` compares an old path's answers with a new
  path's, mention by mention. A row where either side has no answer (it raised, or was never read)
  is BLIND, and a verdict with any blind row is not green: two failures must not count as a match.

Stdlib only: the catalogue, the store and the clock are the host's.
"""

from __future__ import annotations

import operator
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from content_data import observe

__all__ = [
    "BAD_ANSWER",
    "ENTITY_RESOLVER",
    "NO_RESOLVER",
    "RESERVED",
    "RESOLVED",
    "RESOLVER_ERROR",
    "UNDECLARED",
    "Entity",
    "EntityIndex",
    "EntityOverlap",
    "EntityResolver",
    "Refused",
    "parity",
    "resolve_entity",
    "resolver_errors",
    "tally",
]

#: the content-contract kind a pack contributes an EntityResolver under (content 1.3)
ENTITY_RESOLVER = "content_entity_resolver"
#: the dispatcher's own refusals; a resolver may not declare them
NO_RESOLVER, RESOLVER_ERROR, UNDECLARED, BAD_ANSWER = "no_resolver", "resolver_error", "undeclared", "bad_answer"
RESERVED: frozenset[str] = frozenset({NO_RESOLVER, RESOLVER_ERROR, UNDECLARED, BAD_ANSWER})
#: the name `tally` counts a resolved mention under (never a refusal reason)
RESOLVED = "resolved"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class Entity:
    """The one entity a mention names: its `axis`, its canonical `key` on that axis (the id every
    store joins on), and a `display` name when the resolver knows one (None = unknown)."""

    axis: str
    key: str
    display: str | None = None


@dataclass(frozen=True)
class Refused:
    """No entity for this mention on `axis`, and why: `reason` is a slug the resolver declared (or
    one of the dispatcher's `RESERVED` names)."""

    axis: str
    reason: str


Answer = Entity | Refused


@dataclass(frozen=True)
class EntityResolver:
    """A placer of mentions on one axis: `resolve(mention, *, context, as_of)` returns an `Entity`
    or a `Refused` whose reason is in `reasons`. Pure: it reads only its arguments."""

    name: str
    axis: str
    reasons: tuple[str, ...]
    resolve: Callable[..., Answer]
    kind: str = ENTITY_RESOLVER


def resolver_errors(r: EntityResolver) -> list[str]:
    """Why `r` is not a well-formed resolver; empty when it is. Pure."""
    errors: list[str] = []
    if not isinstance(r.axis, str) or not _SLUG.match(r.axis):
        errors.append(f"axis {r.axis!r} must be a [a-z0-9_-] slug")
    if not r.reasons or not all(isinstance(x, str) and _SLUG.match(x) for x in r.reasons):
        errors.append(
            f"reasons {r.reasons!r} must be one or more [a-z0-9_-] slugs (a resolver that cannot refuse guesses)"
        )
    elif clash := sorted(RESERVED.intersection(r.reasons)):
        errors.append(f"reasons {clash} are the dispatcher's own")
    if not callable(r.resolve):
        errors.append("resolve is not callable")
    return errors


class EntityOverlap(ValueError):
    """Two resolvers claim one axis."""


class EntityIndex:
    """The resolvers by axis, built once; an overlap is refused here, by name."""

    def __init__(self, resolvers: Iterable[EntityResolver]) -> None:
        self._by: dict[str, EntityResolver] = {}
        for r in sorted(resolvers, key=lambda x: x.name):
            clash = self._by.get(r.axis)
            if clash is not None:
                raise EntityOverlap(f"resolvers {clash.name!r} and {r.name!r} both resolve axis {r.axis!r}")
            self._by[r.axis] = r

    @property
    def axes(self) -> frozenset[str]:
        """Every axis some resolver places mentions on."""
        return frozenset(self._by)

    def find(self, axis: str) -> EntityResolver | None:
        """The one resolver for `axis`, or None."""
        return self._by.get(axis)


def _held(r: EntityResolver, got: object, mention: str) -> Answer:
    """`got` as the resolver may answer, or the dispatcher's refusal (and the unit degraded)."""
    if isinstance(got, Refused) and got.axis == r.axis:
        if got.reason in r.reasons:
            return got
        observe.degraded(f"entity resolver {r.name}: undeclared reason {got.reason!r} for {mention!r}")
        return Refused(r.axis, UNDECLARED)
    if isinstance(got, Entity) and got.axis == r.axis and isinstance(got.key, str) and got.key:
        return got
    observe.degraded(f"entity resolver {r.name}: {type(got).__name__} is not an answer on axis {r.axis!r}")
    return Refused(r.axis, BAD_ANSWER)


def resolve_entity(
    index: EntityIndex,
    axis: str,
    mention: str,
    *,
    context: Mapping[str, Any] | None = None,
    as_of: datetime | None = None,
) -> Answer:
    """The entity `mention` names on `axis`, or the refusal; see the module rules. Never raises
    for a resolver's fault (that is a counted refusal); raises ValueError for a naive `as_of`."""
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    r = index.find(axis)
    if r is None:
        observe.degraded(f"no entity resolver for axis {axis!r}")
        return Refused(axis, NO_RESOLVER)
    try:
        got = r.resolve(mention, context=dict(context or {}), as_of=as_of)
    except Exception as exc:  # the unit records it; the mention is refused, never guessed
        observe.degraded(f"entity resolver {r.name} on {mention!r}: {type(exc).__name__}: {str(exc)[:80]}")
        return Refused(axis, RESOLVER_ERROR)
    return _held(r, got, mention)


def tally(answers: Iterable[Answer]) -> Counter[str]:
    """`RESOLVED` for every entity, and every refusal by its reason. Pure."""
    return Counter(RESOLVED if isinstance(a, Entity) else a.reason for a in answers)


def _reason_of(a: Answer) -> str:
    return a.reason if isinstance(a, Refused) else RESOLVED


def parity(
    pairs: Iterable[tuple[Answer | None, Answer | None]],
    *,
    same_reason: Callable[[str, str], bool] = operator.eq,
) -> dict[str, Any]:
    """An old path's answers against a new path's, one (old, new) pair per mention. Pure.

    A pair is EQUAL when both name the same entity key, or both refuse for the same reason
    (`same_reason(old, new)`: equality unless the host maps an old path's coarser names onto the
    new ones). None on either side = BLIND (that side raised or never read the mention). Counts:
    `n`, `equal`, `key_diff` (both resolved, keys differ), `new_refusal` (old resolved, new
    refused), `new_accept` (old refused, new resolved), `reason_diff`, `blind`, and each side's
    `tally`. GREEN = at least one pair and every pair compared and equal."""
    n: Counter[str] = Counter()
    old_t: Counter[str] = Counter()
    new_t: Counter[str] = Counter()
    for old, new in pairs:
        n["n"] += 1
        if old is None or new is None:
            n["blind"] += 1
            continue
        old_t[_reason_of(old)] += 1
        new_t[_reason_of(new)] += 1
        if isinstance(old, Entity) and isinstance(new, Entity):
            n["equal" if old.key == new.key else "key_diff"] += 1
        elif isinstance(old, Entity):
            n["new_refusal"] += 1
        elif isinstance(new, Entity):
            n["new_accept"] += 1
        else:
            n["equal" if same_reason(old.reason, new.reason) else "reason_diff"] += 1
    out: dict[str, Any] = {k: n.get(k, 0) for k in ("n", "equal", "key_diff", "new_refusal", "new_accept",
                                                     "reason_diff", "blind")}  # fmt: skip
    out |= {"old": dict(sorted(old_t.items())), "new": dict(sorted(new_t.items()))}
    out["green"] = out["n"] > 0 and out["equal"] == out["n"]
    return out
