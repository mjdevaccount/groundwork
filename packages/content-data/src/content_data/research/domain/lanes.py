"""Which SearXNG lane a search runs on: any category or engine the RUNNING instance loads.

WHY THIS EXISTS. A hard-coded set of four categories (general, news, it, science) silently dropped
anything else, so a caller asking for `social media` or `scientific publications` got the general
lane back and could not tell. SearXNG does the same thing one hop further down: measured against a
live instance, `categories=nosuchcat` returned 29 results from bing/fynd/privacywall/yandex -- the
default fan-out under a name nobody asked for. `engines=NAME` has the identical trap (four
uninstalled engines "answered" 66/58/66/58 results).

So the rule here is: anything SearXNG really has is allowed, and anything it does not have is
REFUSED with the valid names, never quietly replaced. The registry is the instance's own
GET /config (33 categories, 261 engines when measured), cached by the caller. An explicit engine
list may name a DISABLED engine -- SearXNG runs it when asked by name, which is how strict
attribution probes are taken.

The four built-in lanes never touch the registry, so the common path costs no extra request and
keeps working when /config is unreachable. PURE: the registry read is the caller's adapter.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: (categories, engine names) the running SearXNG loads: `parse_config` over its GET /config.
Registry = tuple[frozenset[str], frozenset[str]]
#: (category, engines, error): `error` set means the search must not run.
Resolved = tuple[str | None, list[str] | None, str | None]

BUILTIN = ("general", "news", "it", "science")
#: How long a caller may cache the registry, in seconds.
TTL_S = 600
MAX_ENGINES = 10


def needs_registry(category: str | None, engines: list[str] | str | None) -> bool:
    """PURE. A built-in category with no explicit engine list is decided without the registry."""
    return bool(engines) or (category is not None and category not in BUILTIN)


def normalize_engines(engines: Iterable[object] | str | None) -> list[str]:
    """PURE. Accept a list or a comma string; strip blanks; keep order; de-duplicate."""
    if engines is None:
        return []
    items: Iterable[object] = engines.split(",") if isinstance(engines, str) else engines
    out: list[str] = []
    for e in items:
        name = str(e).strip()
        if name and name not in out:
            out.append(name)
    return out


def resolve(  # noqa: PLR0911 -- one refusal per rule, the ladder IS the returns
    category: object,
    engines: Iterable[object] | str | None,
    registry: Registry | None,
    parked: Mapping[str, str] | None = None,
) -> Resolved:
    """PURE given `registry` = (categories, engine_names) or None. Returns
    (category, engines, error). `error` is a caller-facing sentence naming the valid choices;
    when it is set the search must not run.

    `parked` maps an engine name to the reason it is refused. SearXNG runs a DISABLED engine when
    it is named, so disabling one in its settings alone leaves every caller that names it sending
    requests the source refuses and getting back an empty 200 that reads like "nothing was
    posted". A parked name is refused before the registry is read (even when /config is
    unreadable), with its reason, so the refusal is logged like any other."""
    if category is not None and not isinstance(category, str):
        return None, None, "category must be a string"
    cat = (category or "").strip() or None
    names_given = normalize_engines(engines)
    if len(names_given) > MAX_ENGINES:
        return None, None, f"at most {MAX_ENGINES} engines per search"
    parked = parked or {}
    hit = [e for e in names_given if e in parked]
    if hit:
        return None, None, "engine {} {}".format(" and ".join(repr(e) for e in hit), parked[hit[0]])
    if not needs_registry(cat, names_given):
        return cat, None, None
    if registry is None:
        return (
            None,
            None,
            (
                "the SearXNG registry could not be read, so only the built-in "
                "categories ({}) are accepted right now".format(", ".join(BUILTIN))
            ),
        )
    cats, names = registry
    if cat is not None and cat not in BUILTIN and cat not in cats:
        return None, None, "unknown category {!r}; this SearXNG has: {}".format(cat, ", ".join(sorted(cats)))
    unknown = [e for e in names_given if e not in names]
    if unknown:
        return (
            None,
            None,
            (
                "unknown engine(s) {}; names are exact registry names (e.g. "
                "'brave.news', 'google cse'), {} are loaded".format(", ".join(repr(e) for e in unknown), len(names))
            ),
        )
    return cat, names_given or None, None


def parse_config(cfg: Mapping[str, Any]) -> Registry:
    """PURE. (categories, engine names) from a SearXNG /config document. Engine-declared
    categories are unioned in, so a category only an engine names still validates."""
    cats = set(cfg.get("categories") or ())
    names: set[str] = set()
    for e in cfg.get("engines") or ():
        if e.get("name"):
            names.add(e["name"])
        cats.update(e.get("categories") or ())
    return frozenset(cats), frozenset(names)
