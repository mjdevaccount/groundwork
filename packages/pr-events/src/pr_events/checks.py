"""The checks at a pull request's head, and which of them are the merge queue's rather than the PR's.

A merge queue posts check runs on the head it is holding: Mergify's queue rules ("Rule: ... (queue)",
"Mergify Merge Queue", "Summary"), or an auto-update workflow that merges the base into an armed
branch. Their verdict is on the QUEUE (a batch draft that broke, a superseded update), not on the
PR's code, and GitHub rolls them into the same `statusCheckRollup`. A check run is MACHINERY when:

- the app that posted it is a queue app (`Machinery.apps`, by app slug), or
- it is a run of a queue workflow (`Machinery.workflows`, by the workflow file's name), or
- its payload names NO app at all and its name matches a queue pattern (`Machinery.names`).

A check whose app IS known and is not a queue app is never machinery by name: a workflow job may be
called anything. A status context (the commit-status API) is never machinery.

`rows` reads a head into `CheckRow`s, or `None` when the per-check list is absent or TRUNCATED (a
partial list could hide the one red check); `failing_names` is the PR's own failing checks.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, NamedTuple

__all__ = [
    "DEFAULT",
    "FAIL",
    "OK",
    "CheckRow",
    "Machinery",
    "failing_names",
    "machinery",
    "rows",
]

#: The check states that are a failure. GitHub rolls a CANCELLED check up to FAILURE.
FAIL = frozenset({"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"})
#: The check states that pass.
OK = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
_PENDING = frozenset({"", "PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS"})


def _frozen(m: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(m))


@dataclass(frozen=True)
class Machinery:
    """Which check runs a merge queue posts. Each value is the label `machinery()` returns.

    Attributes:
        apps: app slug (lower case) -> label, for check runs a queue app posts.
        workflows: workflow file name (`x.yml`) -> label, for runs of a queue workflow.
        names: (full-match pattern, label) pairs, read only when the payload names no app.
    """

    apps: Mapping[str, str] = field(default_factory=lambda: {"mergify": "mergify"})
    workflows: Mapping[str, str] = field(
        default_factory=lambda: {"pr-autoupdate.yml": "pr-autoupdate", "pr-autoupdate-self.yml": "pr-autoupdate"}
    )
    names: tuple[tuple[re.Pattern[str], str], ...] = (
        (re.compile(r"Rule: .*\(queue\)|Mergify Merge Queue"), "mergify"),
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "apps", _frozen({k.lower(): v for k, v in self.apps.items()}))
        object.__setattr__(self, "workflows", _frozen(self.workflows))
        object.__setattr__(self, "names", tuple(self.names))

    def __hash__(self) -> int:
        return hash((tuple(sorted(self.apps.items())), tuple(sorted(self.workflows.items())), self.names))


#: Mergify (by app) and an auto-update workflow named `pr-autoupdate.yml` / `pr-autoupdate-self.yml`.
DEFAULT = Machinery()


class CheckRow(NamedTuple):
    """One check at a head.

    Attributes:
        name: the check run's name, or the status context.
        state: a `FAIL` or `OK` state, `PENDING`, or GitHub's own word for anything else.
        machinery: the queue label (`Machinery`) when the queue posted it, `""` when it is the PR's.
    """

    name: str
    state: str
    machinery: str


def _dict(v: object) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def machinery(node: Mapping[str, Any], spec: Machinery = DEFAULT) -> str:
    """The queue label of the machinery that posted this check node, `""` when the check is the PR's own.

    Args:
        node: one `statusCheckRollup.contexts` node (`query.CHECK_FRAGMENT`'s shape).
        spec: which apps, workflows and names are queue machinery.

    Returns:
        The label from `spec`, or `""`.
    """
    if node.get("__typename") != "CheckRun":
        return ""
    suite = node.get("checkSuite")
    app = str(_dict(_dict(suite).get("app")).get("slug") or "").lower()
    if app in spec.apps:
        return spec.apps[app]
    if app:
        workflow = _dict(_dict(_dict(suite).get("workflowRun")).get("workflow"))
        path = str(workflow.get("resourcePath") or "")
        return spec.workflows.get(path.rsplit("/", 1)[-1], "")
    name = str(node.get("name") or "")
    return next((label for pattern, label in spec.names if pattern.fullmatch(name)), "")


def _state(node: Mapping[str, Any]) -> tuple[str, str]:
    if node.get("__typename") == "CheckRun":
        name = str(node.get("name") or "?")
        done = str(node.get("status") or "").upper() == "COMPLETED"
        state = str(node.get("conclusion") or "").upper() if done else "PENDING"
    else:
        name, state = str(node.get("context") or "?"), str(node.get("state") or "").upper()
    if state in FAIL or state in OK:
        return name, state
    return name, "PENDING" if state in _PENDING else state


def rows(commit: Mapping[str, Any] | None, spec: Machinery = DEFAULT) -> list[CheckRow] | None:
    """Every check at the head, or `None` when the per-check list is absent or truncated.

    Args:
        commit: the head commit node (`statusCheckRollup { contexts { totalCount nodes } }`).
        spec: which check runs are queue machinery.

    Returns:
        One `CheckRow` per check, or `None`: a partial list could hide the one red check, so a
        caller reads `None` as "unreadable", never as "no checks".
    """
    ctx = _dict(_dict(_dict(commit).get("statusCheckRollup")).get("contexts"))
    nodes = ctx.get("nodes")
    if not isinstance(nodes, list) or int(ctx.get("totalCount") or 0) > len(nodes):
        return None
    out: list[CheckRow] = []
    for node in nodes:
        if not isinstance(node, Mapping):
            return None
        out.append(CheckRow(*_state(node), machinery(node, spec)))
    return out


def failing_names(commit: Mapping[str, Any] | None, spec: Machinery = DEFAULT) -> list[str]:
    """The PR's OWN failing checks, sorted: queue machinery is never named. `[]` when unreadable.

    Args:
        commit: the head commit node.
        spec: which check runs are queue machinery.

    Returns:
        The names of the failing checks the PR's own head posted.
    """
    return sorted({r.name for r in rows(commit, spec) or [] if r.state in FAIL and not r.machinery})
