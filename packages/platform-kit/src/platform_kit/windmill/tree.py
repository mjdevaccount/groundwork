"""Read the declared schedules out of a Windmill sync tree (`wmill sync pull` layout). `[windmill]`.

A schedule is a file `<path>.schedule.yaml` under the tree root; its Windmill path is the file's
path relative to the root without that suffix (`f/team/nightly.schedule.yaml` -> `f/team/nightly`).
The keys read are the ones `wmill sync` writes: `script_path`, `is_flow`, `schedule`, `timezone`,
`enabled`, `args`. Every other key is the engine's business and is ignored.

    specs = read_tree("windmill")              # -> list[ScheduleSpec], sorted by path
    specs = read_tree("windmill", include=["f/team/"])   # only paths under these prefixes

A tree with no schedule file at all raises `TreeError`: compared against a live workspace, an
empty tree reads as "every live schedule is extra", a verdict that is the tree's absence, not drift.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from ..jobs import ScheduleSpec

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["SUFFIX", "TreeError", "read_tree"]

SUFFIX = ".schedule.yaml"


class TreeError(ValueError):
    """A tree that cannot be read as a set of schedules: absent, empty, or a malformed file."""


def _field(doc: dict[str, object], key: str, kind: type, where: Path) -> object:
    value = doc.get(key)
    if not isinstance(value, kind):
        raise TreeError(f"{where}: {key} is missing or not a {kind.__name__}")
    return value


def _spec(file: Path, path: str) -> ScheduleSpec:
    try:
        doc = yaml.safe_load(file.read_text(encoding="utf-8"))
    except OSError as e:  # unreadable, or a directory that happens to carry the suffix
        raise TreeError(f"{file}: cannot be read ({type(e).__name__})") from e
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise TreeError(f"{file}: not YAML ({e})") from e
    if not isinstance(doc, dict):
        raise TreeError(f"{file}: not a mapping")
    args = doc.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise TreeError(f"{file}: args is not a mapping")
    return ScheduleSpec(
        path=path,
        runnable=str(_field(doc, "script_path", str, file)),
        is_flow=bool(_field(doc, "is_flow", bool, file)),
        cron=str(_field(doc, "schedule", str, file)),
        timezone=str(_field(doc, "timezone", str, file)),
        enabled=bool(_field(doc, "enabled", bool, file)),
        args=args,
    )


def read_tree(root: str | Path, *, include: Iterable[str] = ()) -> list[ScheduleSpec]:
    """Every schedule declared under `root`, sorted by path; `include` keeps only paths starting
    with one of its prefixes (empty: all). Raises `TreeError` when nothing is left to compare."""
    base = Path(root)
    if not base.is_dir():
        raise TreeError(f"{base}: not a directory")
    prefixes = tuple(include)
    out = []
    for file in sorted(base.rglob(f"*{SUFFIX}")):
        path = file.relative_to(base).as_posix()[: -len(SUFFIX)]
        if prefixes and not path.startswith(prefixes):
            continue
        out.append(_spec(file, path))
    if not out:
        raise TreeError(f"{base}: no {SUFFIX} file{' under ' + ', '.join(prefixes) if prefixes else ''}")
    return out
