"""golden -- how the golden harness fires and grades a prompt pack a content pack ships (content 1.4).

A content pack contributes its prompt packs as `content_prompt_packs` (`registry.plugins.PromptPacks`):
a frozen-sha root of `<feature.action>/pack.yaml`. A pack whose golden run needs more than the
manifest says -- the output grammar its producer compiles, the item as the producer fires it, row
graders beyond the role's call graders, a role other than the registered one -- hands those over on
the same contribution, `PromptPacks.golden`, keyed by pack id. The host's harness reads them with
`golden_index`, never by importing the pack's internals.

    Golden(output, prepare=None, extra=None, role=None)
        output   item -> the output type the producer passes (one grammar for live and golden)
        prepare  item -> the item as fired (a producer that sends a user message, not slots); None = as is
        extra    grader name -> a row grader (llm-ports `Grader`), run beside the call graders; None = none
        role     () -> the role the producer fires, when it is not the one the manifest names

`golden_index` joins every contribution's entries into ONE map. A pack id that two contributions
both claim is refused (`GoldenOverlap`, naming both), never last-wins: two graders for one pack would
grade one model two ways, and a silent winner is a harness nobody chose.

Pure: nothing here fires a model or reads a file. `golden_errors` is what the contract check holds a
contribution to; `contract.check` also refuses an entry naming a pack the root does not ship.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

__all__ = ["Golden", "GoldenOverlap", "golden_errors", "golden_index"]


@dataclass(frozen=True)
class Golden:
    """The golden-harness hand-off for ONE prompt pack (see the module docstring)."""

    output: Callable[[Mapping[str, Any]], Any]
    prepare: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None
    extra: Mapping[str, Callable[..., Any]] | None = None
    role: Callable[[], Any] | None = None


class GoldenOverlap(ValueError):
    """Two contributions hand over golden entries for one pack id."""


class _Carries(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def golden(self) -> Mapping[str, Golden] | None: ...


def golden_errors(golden: Mapping[str, Any] | None) -> list[str]:
    """Every way `golden` (pack id -> Golden, or None = none) breaks the hand-off; empty when it holds."""
    if golden is None:
        return []
    if not isinstance(golden, Mapping):
        return [f"golden must be a mapping of pack id -> Golden, got {type(golden).__name__}"]
    errors: list[str] = []
    for pid, g in golden.items():
        if not isinstance(pid, str) or not pid:
            errors.append(f"golden key {pid!r} is not a pack id")
            continue
        if not isinstance(g, Golden):
            errors.append(f"golden[{pid!r}] is a {type(g).__name__}, not a Golden")
            continue
        if not callable(g.output):
            errors.append(f"golden[{pid!r}].output is not callable")
        for slot in ("prepare", "role"):
            fn = getattr(g, slot)
            if fn is not None and not callable(fn):
                errors.append(f"golden[{pid!r}].{slot} is neither None nor callable")
        if g.extra is not None and not isinstance(g.extra, Mapping):
            errors.append(f"golden[{pid!r}].extra is neither None nor a mapping")
            continue
        errors.extend(
            f"golden[{pid!r}].extra[{name!r}] is not a callable grader"
            for name, grader in (g.extra or {}).items()
            if not isinstance(name, str) or not callable(grader)
        )
    return errors


def golden_index(contributions: Iterable[_Carries]) -> dict[str, Golden]:
    """pack id -> Golden over every contribution, in order. Raises GoldenOverlap when two
    contributions claim one pack id (both names in the message)."""
    out: dict[str, Golden] = {}
    owner: dict[str, str] = {}
    for c in contributions:
        for pid, g in (c.golden or {}).items():
            if pid in out:
                raise GoldenOverlap(f"pack {pid!r} has golden entries from both {owner[pid]!r} and {c.name!r}")
            out[pid], owner[pid] = g, c.name
    return out
