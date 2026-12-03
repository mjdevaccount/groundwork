"""market -- a content pack's work-market producers, as a contribution (content 1.5).

A content pack whose enrichment runs as background model work declares those producers on an
llm-ports action registry and hands it over from a plugin's `market_actions()` hook, which the
host loads with `llm_ports.market.load_packs`. It contributes that plugin as kind
`content_market_actions`:

    MarketActions(name, module)
        name    the contribution's key in the pack's manifest (`provides.content_market_actions`)
        module  the plugin: any object with a callable `market_actions` (llm-ports validates the
                hook and the registry it returns when the host loads it)

The host reads every contribution with `market_builtins(found)` -- `(name, module)` pairs in name
order, the shape llm-ports' `load_packs(builtins=)` takes -- so its dispatcher loads a pack's
producers through the contract, never through an import of the pack's internals. `check` refuses a
contribution whose module has no callable `market_actions`, and one module contributed twice (its
actions would load twice), across packs.

Pure: nothing here imports llm-ports, calls the hook or loads an action.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

__all__ = ["MARKET_ACTIONS", "MarketActions", "MarketOverlap", "market_builtins", "market_errors"]

#: the contribution kind
MARKET_ACTIONS = "content_market_actions"


@dataclass(frozen=True)
class MarketActions:
    """One pack's work-market producers (see the module docstring)."""

    name: str
    module: object
    kind: str = MARKET_ACTIONS


class MarketOverlap(ValueError):
    """One plugin module contributed under two names."""


def market_errors(m: MarketActions) -> list[str]:
    """Every way `m` breaks the kind; empty when it holds."""
    errors: list[str] = []
    if not isinstance(m.name, str) or not m.name:
        errors.append(f"name {m.name!r} is not a contribution name")
    if not callable(getattr(m.module, "market_actions", None)):
        errors.append(f"module {type(m.module).__name__} has no callable market_actions hook")
    return errors


def market_builtins(found: Mapping[str, object] | Iterable[MarketActions]) -> tuple[tuple[str, object], ...]:
    """`(name, module)` for every MarketActions in `found` (a `check()` kind map or an iterable), in
    name order. Raises MarketOverlap when one module is contributed under two names."""
    items = found.values() if isinstance(found, Mapping) else found
    held = sorted((m for m in items if isinstance(m, MarketActions)), key=lambda m: m.name)
    seen: dict[int, str] = {}
    for m in held:
        if id(m.module) in seen:
            raise MarketOverlap(f"one module is contributed as both {seen[id(m.module)]!r} and {m.name!r}")
        seen[id(m.module)] = m.name
    return tuple((m.name, m.module) for m in held)
