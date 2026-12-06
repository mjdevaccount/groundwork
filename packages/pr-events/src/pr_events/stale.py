"""STALE: a ready pull request that has sat still -- the one an event watch never says, because nothing changes.

A PR whose checks went green and that nothing lands, a held dependency update, a red nobody is
fixing: none of them changes, so none says RED, CONFLICT or BEHIND again. `engine.Watch` keeps a
clock per PR and says STALE when it has not moved for `Stale.after`.

What counts as MOVING is the PR's `fingerprint`:

- a person's PR: its head SHA, its check rollup, a conflict, its labels, draft and auto-merge state.
  The merge state (BEHIND, BLOCKED, CLEAN) is left out: it churns whenever the base moves, which is
  not this PR's progress.
- a bot's PR (`Stale.bots`, by author login): the same without the head and rollup. A dependency
  bot re-pushes its own branch onto the new base again and again; that is not progress, and a held
  update would otherwise never read as still.

The clock of a PR seen for the first time is seeded from the answer itself (`seed`): the newest of
its creation, its head commit's date and its checks' completion times (a bot's PR: its creation),
so a watch started now sees a PR parked for hours as parked.

A merge queue holds PRs that look still while it works: a PR the queue carries -- a queue check
pending at its head, or its number named (`#N`) in a batch PR's title -- is not STALE while a batch
PR of its repository (`Stale.batch_heads`, by head branch prefix) has itself moved within
`Stale.after`. A queue whose batches have all stopped holds nothing.

The verdict (`Stale.verdict`) says WHY it sits: `summary` by default (RED, CONFLICT, PENDING,
QUEUED, NO_CHECKS, GREEN, UNREADABLE). STALE is said once per (PR, verdict) for one still streak,
and again only when the verdict changes or `Stale.restate` has passed since the PR's last STALE.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from pr_events import checks
from pr_events._shape import dict_, head, nodes

__all__ = [
    "BATCH_HEADS",
    "Stale",
    "Verdict",
    "age_text",
    "author",
    "batch_numbers",
    "fingerprint",
    "queue_pending",
    "seed",
    "summary",
    "ts",
]

#: `(repository label, PR node) -> (verdict, detail)`: why a still PR sits. The verdict is the dedup key.
Verdict = Callable[[str, Mapping[str, Any]], tuple[str, str]]
#: Mergify's batch PRs (its draft "merge queue: ..." PRs) are opened from these branches.
BATCH_HEADS = ("mergify/merge-queue/",)
_NUM = re.compile(r"#(\d+)\b")


def ts(text: object) -> datetime | None:
    """A GitHub timestamp (`2026-01-10T12:00:00Z`) as an aware datetime; `None` when absent or zoneless."""
    try:
        t = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None  # a datetime without a zone is no time at all here


def author(pr: Mapping[str, Any]) -> str:
    """The PR author's login, lower case, without an app's `app/` prefix or `[bot]` suffix (`""` unknown)."""
    login = str(dict_(pr.get("author")).get("login") or "").lower()
    return login.removeprefix("app/").removesuffix("[bot]")


def fingerprint(pr: Mapping[str, Any], *, bot: bool) -> tuple[object, ...]:
    """What must change for the PR to count as moving (the module docstring says why each part).

    Args:
        pr: one PR node (`query.PR_FIELDS` + the head).
        bot: the PR is a bot's, whose own re-pushes are not progress.

    Returns:
        A comparable tuple.
    """
    labels = tuple(sorted(str(n.get("name")) for n in nodes(pr.get("labels"))))
    base: tuple[object, ...] = (
        pr.get("mergeable") == "CONFLICTING",
        labels,
        bool(pr.get("isDraft")),
        bool(pr.get("autoMergeRequest")),
    )
    if bot:
        return base
    commit = head(pr)
    return (*base, str(commit.get("oid") or ""), str(dict_(commit.get("statusCheckRollup")).get("state") or ""))


def seed(pr: Mapping[str, Any], *, bot: bool) -> datetime | None:
    """When the PR last moved, read from the answer itself; `None` when nothing in it is dated.

    Args:
        pr: one PR node.
        bot: a bot's PR is dated by its creation alone (its own pushes are not progress).

    Returns:
        The newest of its creation, and for a person's PR its head commit's date and every check's
        completion (a check run's `completedAt`, a status's `createdAt`).
    """
    times = [ts(pr.get("createdAt"))]
    if not bot:
        commit = head(pr)
        times.append(ts(commit.get("committedDate")))
        ctx = dict_(dict_(commit.get("statusCheckRollup")).get("contexts"))
        times += [ts(n.get("completedAt") or n.get("createdAt")) for n in nodes(ctx)]
    dated = [t for t in times if t is not None]
    return max(dated) if dated else None


def batch_numbers(pr: Mapping[str, Any]) -> set[int]:
    """The PR numbers a batch PR's title names (`merge queue: checking #12 + #14 ...`)."""
    return {int(n) for n in _NUM.findall(str(pr.get("title") or ""))}


def queue_pending(pr: Mapping[str, Any], spec: checks.Machinery = checks.DEFAULT) -> bool:
    """A merge queue's own check is still running at the PR's head: the queue holds it."""
    return any(r.machinery and r.state == "PENDING" for r in checks.rows(head(pr), spec) or [])


def summary(label: str, pr: Mapping[str, Any], spec: checks.Machinery = checks.DEFAULT) -> tuple[str, str]:
    """The default verdict: why the PR sits, from its own fields alone.

    Args:
        label: the repository's label (unused here; the `Verdict` signature).
        pr: one PR node.
        spec: which check runs are queue machinery.

    Returns:
        `(verdict, detail)`: UNREADABLE (the check list is truncated), RED (its own checks failed),
        CONFLICT, PENDING (its own checks still running), QUEUED (a queue check running),
        NO_CHECKS, or GREEN (nothing pending, nothing landed it).
    """
    del label
    commit = head(pr)
    rows = checks.rows(commit, spec)
    if rows is None:
        rollup = str(dict_(commit.get("statusCheckRollup")).get("state") or "?")
        return "UNREADABLE", f"check list unreadable, rollup {rollup}"
    own = [r for r in rows if not r.machinery]
    fails = sorted({r.name for r in own if r.state in checks.FAIL})
    running = sorted({r.name for r in own if r.state == "PENDING"})
    ladder = (  # the first that holds is the verdict
        (bool(fails), "RED", "fail=" + ",".join(fails)),
        (pr.get("mergeable") == "CONFLICTING", "CONFLICT", "merge the base in and resolve it"),
        (bool(running), "PENDING", "running=" + ",".join(running)),
        (any(r.machinery and r.state == "PENDING" for r in rows), "QUEUED", "a queue holds it, no batch moving"),
        (not own, "NO_CHECKS", "no check of its own has reported at this head"),
    )
    return next(((v, d) for hit, v, d in ladder if hit), ("GREEN", "every check passed and nothing has landed it"))


def age_text(age: timedelta) -> str:
    """`45m`, `1.6h`, `3.2d`."""
    minutes = age.total_seconds() / 60
    if minutes < 60:
        return f"{minutes:.0f}m"
    if minutes < 48 * 60:
        return f"{minutes / 60:.1f}h"
    return f"{minutes / 1440:.1f}d"


def _bots(v: Collection[str]) -> frozenset[str]:
    return frozenset(s.lower().removeprefix("app/").removesuffix("[bot]") for s in v)


@dataclass(frozen=True)
class Stale:
    """When a still PR is STALE, and what it says.

    Attributes:
        after: how long a PR must sit still (and how recently a batch must have moved to hold its PRs).
        restate: a STALE PR is said again after this long, verdict unchanged.
        bots: author logins whose own pushes are not progress (`renovate`, `dependabot`).
        batch_heads: head-branch prefixes of a merge queue's batch PRs.
        verdict: why it sits (`summary` when `None`).
        urgent: verdicts said at FIRST sight, not after `after`: the ones that only a person clears
            (a held bot update, a green PR nothing will land). Said once per (PR, verdict), again
            after `restate`.
    """

    after: timedelta = timedelta(minutes=60)
    restate: timedelta = timedelta(hours=4)
    bots: frozenset[str] = field(default_factory=frozenset)
    batch_heads: tuple[str, ...] = BATCH_HEADS
    verdict: Verdict | None = None
    urgent: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.after <= timedelta(0) or self.restate <= timedelta(0):
            raise ValueError(f"after and restate must be positive: {self.after}, {self.restate}")
        object.__setattr__(self, "bots", _bots(self.bots))
        object.__setattr__(self, "batch_heads", tuple(self.batch_heads))
        object.__setattr__(self, "urgent", frozenset(self.urgent))

    def is_bot(self, pr: Mapping[str, Any]) -> bool:
        """The PR's author is one of `bots`."""
        return author(pr) in self.bots

    def is_batch(self, pr: Mapping[str, Any]) -> bool:
        """The PR is a merge queue's batch PR (its head branch starts with one of `batch_heads`)."""
        return str(pr.get("headRefName") or "").startswith(self.batch_heads)  # () matches nothing
