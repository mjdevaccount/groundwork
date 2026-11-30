"""filters -- a pack's item-quality rule, declared as data (content 1.12).

A normalizer turns a raw record into a `ContentItem`; it does not decide whether that item is worth a
reader. Before this kind, that decision lived inside each pack's ingest code (a notification that
only points at the real post, boilerplate wrapped round a body), so the host could not say how many
items a source refused, or why, and a second pack re-wrote the same gate with its own counting.

A pack contributes each rule as kind `content_item_filter`:

    ItemFilter(name, sources, reasons=(), refuse=None, clean=None)
        name     the contribution's key (`provides.content_item_filter`), a slug
        sources  the source ids (content.yaml `id`) the rule applies to, one or more
        reasons  every refusal reason `refuse` may return, slugs: a reason not declared here is a
                 finding, so the refused-by-reason count is a closed set a watcher can read
        refuse   `refuse(item, raw) -> reason | None`: None keeps the item. `raw` is the record the
                 normalizer read, so a rule may use a field the item does not carry (a subject line)
        clean    `clean(item) -> ContentItem`: the item with its body cleaned; it may change only
                 the body (`apply` holds it to that)

At least one of `refuse` / `clean` is given. `apply(item, raw, filters)` runs every filter naming the
item's source in contribution order: each `clean` first, then each `refuse`; the first refusal wins.
The conformance kit runs the same `apply` over a domain's synthetic fixtures.

Pure: no SQL, no clock, no I/O.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = ["ITEM_FILTER", "FilterVerdict", "ItemFilter", "apply", "filter_errors"]

#: the contribution kind
ITEM_FILTER = "content_item_filter"

_SLUG = re.compile(r"^[a-z][a-z0-9_-]{0,59}$")
_REASON = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


@dataclass(frozen=True)
class ItemFilter:
    """One item-quality rule a pack declares (see the module docstring)."""

    name: str
    sources: tuple[str, ...]
    reasons: tuple[str, ...] = ()
    refuse: Callable[[Any, Mapping[str, Any]], str | None] | None = None
    clean: Callable[[Any], Any] | None = None
    kind: str = ITEM_FILTER


@dataclass(frozen=True)
class FilterVerdict:
    """What `apply` decided: the (cleaned) item, or None with the refusing filter and its reason.
    `errors` names a filter that broke the contract on this item (an undeclared reason, a clean that
    touched more than the body); the item is then kept unchanged by that filter."""

    item: Any | None
    by: str | None = None
    reason: str | None = None
    errors: tuple[str, ...] = ()


def filter_errors(f: ItemFilter) -> list[str]:
    """Every way `f` breaks the kind on its own; empty when it holds."""
    errors: list[str] = []
    if not (isinstance(f.name, str) and _SLUG.match(f.name)):
        errors.append(f"name {f.name!r} is not a slug")
    if not (isinstance(f.sources, tuple) and f.sources):
        errors.append("sources must be a non-empty tuple of source ids")
    else:
        errors.extend(f"source {s!r} is not a slug" for s in f.sources if not (isinstance(s, str) and _SLUG.match(s)))
    if f.refuse is None and f.clean is None:
        errors.append("neither refuse nor clean is given")
    for attr in ("refuse", "clean"):
        if getattr(f, attr) is not None and not callable(getattr(f, attr)):
            errors.append(f"{attr} is not callable")
    if not isinstance(f.reasons, tuple):
        errors.append("reasons must be a tuple")
    else:
        errors.extend(f"reason {r!r} is not a slug" for r in f.reasons if not (isinstance(r, str) and _REASON.match(r)))
        if f.refuse is not None and not f.reasons:
            errors.append("refuse is given but no reasons are declared")
    return errors


def _cleaned(name: str, clean: Callable[[Any], Any], item: Any) -> tuple[Any, str | None]:
    out = clean(item)
    if not dataclasses.is_dataclass(out) or isinstance(out, type) or dataclasses.replace(out, body=item.body) != item:
        return item, f"{name}: clean changed more than the body"
    return out, None


def apply(item: Any, raw: Mapping[str, Any], filters: Iterable[ItemFilter]) -> FilterVerdict:
    """Run every filter whose `sources` name the item's source (`item.uses[0]`): cleans, then refusals."""
    mine = [f for f in filters if item.uses and item.uses[0] in f.sources]
    errors: list[str] = []
    for f in mine:
        if f.clean is not None:
            item, err = _cleaned(f.name, f.clean, item)
            if err:
                errors.append(err)
    for f in mine:
        if f.refuse is None:
            continue
        reason = f.refuse(item, raw)
        if reason is None:
            continue
        if reason not in f.reasons:
            errors.append(f"{f.name}: refused with undeclared reason {reason!r}")
            continue
        return FilterVerdict(None, by=f.name, reason=reason, errors=tuple(errors))
    return FilterVerdict(item, errors=tuple(errors))
