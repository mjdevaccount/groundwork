"""`push_plan`: what a `wmill sync push --dry-run --json-output` plan means, item by item. Pure.

The Windmill CLI plans a push per FILE (`{"success": true, "total": N, "changes": [{"type", "path"}]}`),
and says nothing about whether a delete removes a whole ITEM or one file of an item the tree still
has. A caller that archives what a plan "deletes" must know which: a flow is `flow.yaml` plus one
file per inline script and lock, so a step dropped from an in-tree flow plans
`deleted x.flow/old_step.py` beside `edited x.flow/flow.yaml`, and archiving `x` for it would take
down a live, scheduled flow.

    plan = parse(json.loads(text))                # PlanUnreadable when it is not the CLI's result
    rows = classify(plan, Path("windmill"))        # one Row per tree change / live-only item

A `Row` is one of:
  `change`  an add or edit: the tree spells something live does not (`detail` = the CLI's type)
  `file`    a deleted file of an item the tree still has: a TREE change, never something to archive
  `flow` / `script` / `schedule` / `trigger`
            an item live holds and the tree does not (its defining file deleted AND the item gone
            from the tree); `--keep-deleted` leaves it, so no push converges it

An item's own files (a gone flow's inline scripts and locks, a gone script's code and lock) fold
into its one row. `diff_signs` turns `--show-diffs` colour into a sign, since the CLI marks a
diff's direction ONLY by colour and any log strips it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["Change", "Plan", "PlanUnreadable", "Row", "RowKind", "classify", "diff_signs", "parse"]

RowKind = Literal["change", "file", "flow", "script", "schedule", "trigger"]

_FLOW = re.compile(r"(.+?)(?:\.flow|__flow)/flow\.yaml")
_IN_FLOW = re.compile(r"(.+?)(?:\.flow|__flow)/")
_TRIGGER = re.compile(r"(.+?)\.[a-z]+_trigger\.yaml")
_CODE = re.compile(r"\.(py|ts|js|go|sh|bash|sql|ps1|php|rs|script\.yaml|script\.lock)$")
_SCRIPT_FILE = re.compile(r"\.(script\.yaml|script\.lock|[a-z0-9]+)$")
_SGR = re.compile(r"\x1b\[([0-9;]*)m")


class PlanUnreadable(ValueError):
    """The input is not the CLI's dry-run result object: not an object, `success` not true, `total`
    not an int, or `total` disagreeing with the number of changes. Never read as "nothing to do"."""


@dataclass(frozen=True)
class Change:
    type: str
    path: str


@dataclass(frozen=True)
class Plan:
    total: int
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class Row:
    kind: RowKind
    path: str
    detail: str = ""


def parse(result: object) -> Plan:
    """The dry-run result object as a `Plan`. Raises PlanUnreadable on anything else."""
    if not isinstance(result, Mapping) or result.get("success") is not True:
        raise PlanUnreadable("not a successful dry-run result object")
    total, changes = result.get("total"), result.get("changes")
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(changes, list):
        raise PlanUnreadable("total is not an int, or changes is not a list")
    if len(changes) != total:
        raise PlanUnreadable(f"total {total} disagrees with {len(changes)} change(s)")
    if not all(
        isinstance(c, Mapping) and isinstance(c.get("type"), str) and isinstance(c.get("path"), str) for c in changes
    ):
        raise PlanUnreadable("a change is not an object with a string type and path")
    return Plan(total, tuple(Change(c["type"], c["path"]) for c in changes))


def _lister(tree: Path) -> Callable[[str], Sequence[str]]:
    """Lists a tree directory. ABSENT (no such directory) is an empty listing: the item is gone.
    Any other OSError (permission, I/O) propagates: a directory that could not be read must never
    read as "gone from the tree", which is what an archive decides from."""

    def names(directory: str) -> Sequence[str]:
        try:
            return os.listdir(tree / directory)
        except (FileNotFoundError, NotADirectoryError):
            return ()

    return names


def classify(plan: Plan, tree: Path, *, listdir: Callable[[str], Sequence[str]] | None = None) -> list[Row]:
    """One `Row` per add/edit (`change`, in plan order), then one per deleted file of an in-tree item
    (`file`) or live-only item (`flow`/`script`/`schedule`/`trigger`), first-seen order, deduplicated.
    `tree` is the checkout's Windmill tree; `listdir(relative_dir)` lists it (injected for a test).
    A directory that exists but cannot be listed raises its OSError: never read as "gone"."""
    ls = listdir or _lister(tree)

    def in_tree(stem: str, flow: bool) -> bool:
        directory, base = os.path.split(stem)
        found = ls(directory)
        if flow:
            return f"{base}.flow" in found or f"{base}__flow" in found
        return any(n.startswith(base + ".") and _CODE.search(n) for n in found)

    def kind_of(path: str) -> tuple[RowKind, str]:
        m, t = _FLOW.fullmatch(path), _TRIGGER.fullmatch(path)
        if m and not in_tree(m.group(1), flow=True):
            return "flow", m.group(1)
        if path.endswith(".script.yaml") and not in_tree(path[: -len(".script.yaml")], flow=False):
            return "script", path[: -len(".script.yaml")]
        if path.endswith(".schedule.yaml") and not _IN_FLOW.match(path):
            return "schedule", path[: -len(".schedule.yaml")]
        if t and not _IN_FLOW.match(path):
            return "trigger", t.group(1)
        return "file", path

    rows = [Row("change", c.path, c.type) for c in plan.changes if c.type != "deleted"]
    deleted = [c.path for c in plan.changes if c.type == "deleted"]
    kinds = [kind_of(p) for p in deleted]
    gone_flows = {v for k, v in kinds if k == "flow"}
    gone_scripts = {v for k, v in kinds if k == "script"}

    def folded(path: str) -> bool:
        m = _IN_FLOW.match(path)
        if m:
            return m.group(1) in gone_flows
        return _SCRIPT_FILE.sub("", path) in gone_scripts

    seen: set[tuple[RowKind, str]] = set()
    for (kind, value), path in zip(kinds, deleted, strict=True):
        if (kind == "file" and folded(path)) or (kind, value) in seen:
            continue
        seen.add((kind, value))
        rows.append(Row(kind, value))
    return rows


def diff_signs(lines: Iterable[str]) -> Iterator[str]:
    """`sync push --dry-run --show-diffs` output with its colour turned into a leading sign: `+ ` the
    tree has it and live does not (green), `- ` live has it and the tree does not (red), `  `
    context. The colour state carries across lines, as a terminal's does."""
    cur: str | None = None
    for line in lines:
        parts = _SGR.split(line.rstrip("\n"))
        text, first = "", None
        for i, part in enumerate(parts):
            if i % 2:
                for code in part.split(";"):
                    cur = None if code in ("", "0", "39") else (code if code in ("31", "32") else "ctx")
            else:
                if part and first is None:
                    first = cur
                text += part
        yield {"32": "+ ", "31": "- "}.get(first or "", "  ") + text
