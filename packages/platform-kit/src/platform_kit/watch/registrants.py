"""Populate a watchdog registry by DISCOVERY: find the modules whose source registers a spec, import
only those (standard library).

A registry contains only what someone imported. When an endpoint imports its registrants by hand,
that import list IS the registry definition, and a new watchdog module nobody added there registers
correctly, tests correctly and does not exist in production: a guard that exists where it cannot
fire. A hand list kept twice (an import tuple and a name tuple) drifts the same way. Discovery makes
the registration itself the one edit: the module that calls the registry is found.

It reads SOURCE TEXT and imports only the modules carrying the caller's registration marker, so it
never drags every module's dependencies into the process. Which modules register is still reviewed
on purpose, in the diff that adds the registration.

FAIL LOUD: finding nothing raises when `required` (an empty registry must never read as "all
quiet"). The marker is the caller's: it names the caller's own registration spellings.

    MARKER = re.compile(r"@watchdogs\\.watchdog\\(|watchdogs\\.register\\(")
    mods = discover(Path(__file__).parent, "app.checks", MARKER, skip={"runner"})
    load(mods)                       # the WatchRunner's `load_registrants` hook
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import re
    from collections.abc import Collection, Iterable

__all__ = ["NoRegistrantsError", "discover", "load"]


class NoRegistrantsError(RuntimeError):
    """Discovery found no registering module where at least one was required."""


def discover(
    root: Path,
    pkg: str,
    marker: re.Pattern[str],
    *,
    skip: Collection[str] = (),
    required: bool = True,
) -> tuple[str, ...]:
    """Dotted names of the modules under `root` (recursively) whose source matches `marker`, sorted.

    Args:
        root: the package directory to read.
        pkg: its dotted name; a module's name is `pkg` + its path under `root`.
        marker: what a registering call site looks like in source.
        skip: module stems never returned (the runner and this discovery's own caller).
        required: finding none raises `NoRegistrantsError`; False for a package that may hold none.

    A file that cannot be decoded raises (a registrant that cannot be read is not "none").
    """
    out: list[str] = []
    for p in sorted(Path(root).rglob("*.py")):
        if "__pycache__" in p.parts or p.stem in skip:
            continue
        if marker.search(p.read_text(encoding="utf-8-sig")):
            rel = p.relative_to(root).with_suffix("")
            out.append(".".join((pkg, *rel.parts)))
    if not out and required:
        raise NoRegistrantsError(f"no registering module found under {root}: an empty registry is not a quiet one")
    return tuple(out)


def load(modules: Iterable[str]) -> tuple[str, ...]:
    """Import every module (each import registers its specs); -> the names imported, in order.
    An import that raises propagates: a registrant that cannot load is a broken watch, not a quiet one."""
    done: list[str] = []
    for m in modules:
        importlib.import_module(m)
        done.append(m)
    return tuple(done)
