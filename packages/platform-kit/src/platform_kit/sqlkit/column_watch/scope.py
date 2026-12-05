"""What the column watch is NOT looking at, and why: the scope verdict (standard library).

A watch over a hand-listed set of tables is only as good as the list, and the list is silent about
every table nobody put on it. This splits every table that carries rows into the four things it can
be: WATCHED, EXCUSED (a recorded reason it is not the watch's subject), BACKLOGGED (named in a
shrink-only debt list: "nobody has looked at this yet") or UNDECIDED (none of those -- a table
someone created since the backlog was measured, and nobody decided anything about it).

Two findings, two pieces of evidence:

* `undecided` -- carries rows, not watched, no reason, not backlogged. Close it by watching the
  table or writing why not.
* `stale_backlog` -- a backlog name that is now watched, now excused, or gone. The entry suppresses
  nothing and hides that the debt shrank; an acknowledgement that outlives its condition is
  permanent silence. Checked against `watched` FIRST, so the two lists never both claim a table.
* `n_excused`, `n_backlog` -- counts, None when the catalog could not be read (`unreadable()`):
  this is a coverage question, and a zero would read as full coverage.

The backlog is NOT an allow-list: an allow entry says "this column is NULL and that is fine"; a
backlog name says "nobody has looked at this table", a debt with a number. `reads.scope_probe`
runs this against the live catalog and is the `ScopeFn` the watch's `Io.scope` takes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

__all__ = ["ScopeRules", "classify_scope", "unreadable"]


def _frozen(m: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(m))


@dataclass(frozen=True)
class ScopeRules:
    """The recorded reasons a table is out of the watch's scope, and the backlog.

    Attributes:
        exact: `schema.table` -> reason.
        prefix: a name prefix (a whole schema, `staging.`) -> reason.
        fragment: a substring anywhere in the name -> reason.
        backlog: tables nobody has decided about yet (shrink-only by construction: a stale entry
            is a finding).

    Precedence: exact, then prefix, then fragment, each in declaration order.
    """

    exact: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    prefix: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    fragment: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    backlog: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        for name in ("exact", "prefix", "fragment"):
            m: Mapping[str, str] = getattr(self, name)
            for key, why in m.items():
                if not key or not str(why).strip():
                    raise ValueError(f"ScopeRules.{name}: {key!r} needs a non-empty key and a non-blank reason")
            object.__setattr__(self, name, _frozen(m))
        object.__setattr__(self, "backlog", frozenset(self.backlog))

    def out_of_scope(self, table: str) -> str | None:
        """The recorded reason `table` is not the watch's subject, or None (no decision made)."""
        if (why := self.exact.get(table)) is not None:
            return why
        for prefix, why in self.prefix.items():
            if table.startswith(prefix):
                return why
        for frag, why in self.fragment.items():
            if frag in table:
                return why
        return None


def classify_scope(with_rows: Collection[str], watched: Collection[str], rules: ScopeRules) -> dict[str, Any]:
    """Every table carrying rows, split by `rules` -> `undecided`, `stale_backlog` (findings, sorted),
    `n_excused`, `n_backlog` (evidence). Pure."""
    rows, seen = set(with_rows), set(watched)
    undecided = sorted(t for t in rows if t not in seen and t not in rules.backlog and rules.out_of_scope(t) is None)
    stale = sorted(t for t in rules.backlog if t in seen or rules.out_of_scope(t) is not None or t not in rows)
    excused = sum(1 for t in rows if t not in seen and rules.out_of_scope(t) is not None)
    return {
        "undecided": undecided,
        "stale_backlog": stale,
        "n_excused": excused,
        "n_backlog": len(rules.backlog) - len(stale),
    }


def unreadable(note: str = "catalog unreadable: coverage UNKNOWN, not complete") -> dict[str, Any]:
    """The verdict when the catalog could not be read: no findings claimed, every count None."""
    return {"undecided": [], "stale_backlog": [], "n_excused": None, "n_backlog": None, "note": note}
