"""Reads in, events out: what each open pull request shows at its head, each said once per (PR, SHA).

Events (`Event.kind`):

- `RED`: the PR's OWN checks failed at its head (`checks.failing_names`: queue machinery is never
  the PR's red). When the per-check list cannot be read (truncated) and the rollup says FAILURE,
  it is RED with the list named unreadable: an unreadable list never reads as green.
- `CONFLICT`: `mergeable == CONFLICTING`; no queue resolves it.
- `BEHIND`: only where nothing updates the repository's branches (no queue, no updater workflow):
  there BEHIND is stuck. Where something does, BEHIND is the queue's normal state, and silent.
- `GONE`: the PR left the open list (merged or closed).
- `BLIND`: a repository's read failed (any page of it), or its open list was still truncated after
  `max_pages` pages -- once per streak, with the reader's own words. A blind repository carries its
  PRs from the last full read, so it never reads as every PR GONE.

A push is a new head and may say an event again; the same head never does. A draft is not watched.
The memory is one entry per open PR (its head and the kinds said there): a new head replaces it, GONE
drops it.
`Watch` takes the reader and the "does something update this repository's branches" predicate as
arguments, so it runs against a fake as easily as against `gh`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pr_events import checks, query
from pr_events.query import Reader

__all__ = ["MAX_PAGES", "Event", "Kind", "Reader", "Watch", "events"]

Kind = Literal["RED", "CONFLICT", "BEHIND", "GONE", "BLIND"]


@dataclass(frozen=True)
class Event:
    """One event, said once.

    Attributes:
        kind: what happened.
        repo: the repository's label (`Watch`'s `label`).
        number: the PR number; `None` for a repository's BLIND.
        sha: the head's first 8 hex digits (`?` unknown); `None` for GONE and BLIND.
        detail: the merge state and the event's evidence (failing checks, the reader's words).
    """

    kind: Kind
    repo: str
    number: int | None = None
    sha: str | None = None
    detail: str = ""

    def __str__(self) -> str:
        if self.number is None:
            return f"{self.kind} {self.repo}: {self.detail}"
        where = f"{self.kind} {self.repo}#{self.number}"
        if self.sha is None:
            return where
        return f"{where} @{self.sha} {self.detail}".rstrip()


def _dict(v: object) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def _nodes(v: object) -> list[Mapping[str, Any]]:
    nodes = _dict(v).get("nodes")
    return [n for n in nodes if isinstance(n, Mapping)] if isinstance(nodes, list) else []


def events(
    repo: str,
    pr: Mapping[str, Any],
    *,
    self_updating: bool,
    spec: checks.Machinery = checks.DEFAULT,
    flag_labels: Iterable[str] = (),
) -> list[Event]:
    """The events this PR shows now. Pure: the caller dedups per (PR, SHA, kind).

    Args:
        repo: the repository's label, carried into each event.
        pr: one `pullRequests.nodes` entry (`query.pr_query`'s shape).
        self_updating: something merges the base into this repository's branches (BEHIND is silent).
        spec: which check runs are queue machinery.
        flag_labels: labels named in the detail when the PR carries them (a queue's `queued`).

    Returns:
        RED, CONFLICT and BEHIND, in that order, each when it holds.
    """
    heads = _nodes(pr.get("commits"))
    commit = _dict(heads[0].get("commit")) if heads else {}
    sha = str(commit.get("oid") or "?")[:8]
    mss = str(pr.get("mergeStateStatus") or "?")
    labels = {str(n.get("name")) for n in _nodes(pr.get("labels"))}
    tail = " ".join([mss, *(f for f in flag_labels if f in labels)])
    num = int(pr["number"])
    out: list[Event] = []
    fails = checks.failing_names(commit, spec)
    rollup = str(_dict(commit.get("statusCheckRollup")).get("state") or "").upper()
    if fails:
        out.append(Event("RED", repo, num, sha, f"{tail} fail={','.join(fails)}"))
    elif checks.rows(commit, spec) is None and rollup in checks.FAIL:
        out.append(Event("RED", repo, num, sha, f"{tail} fail=? (check list unreadable, rollup {rollup})"))
    if pr.get("mergeable") == "CONFLICTING":
        out.append(Event("CONFLICT", repo, num, sha, tail))
    if mss == "BEHIND" and not self_updating:
        out.append(Event("BEHIND", repo, num, sha, f"{tail} (nothing updates this repo's branches)"))
    return out


#: Pages one repository's read follows before it is truncated (BLIND): `page` x this many open PRs.
MAX_PAGES = 10


class Watch:
    """The watch over a list of repositories: `tick()` reads each once and returns what is new.

    Args:
        repos: `owner/name` slugs.
        read: the GraphQL reader (`gh.graphql`, or the caller's own retried one).
        self_updating: slug -> something updates this repository's PR branches (a merge queue).
            Asked once per repository, here. A repository whose updater workflow (`updaters`) is on
            its default branch counts as updating too, read on every tick.
        updaters: workflow file names that, present on the default branch, update PR branches.
        spec: which check runs are queue machinery.
        flag_labels: labels named in an event's detail when the PR carries them.
        label: slug -> the name an event shows (default: the slug).
        page: open PRs per read (`query.PR_PAGE`).
        max_pages: pages followed per repository per tick before the read is truncated.
    """

    def __init__(
        self,
        repos: Sequence[str],
        read: Reader,
        self_updating: Callable[[str], bool],
        *,
        updaters: Sequence[str] = ("pr-autoupdate.yml",),
        spec: checks.Machinery = checks.DEFAULT,
        flag_labels: Sequence[str] = (),
        label: Callable[[str], str] = str,
        page: int = query.PR_PAGE,
        max_pages: int = MAX_PAGES,
    ) -> None:
        if not repos:
            raise ValueError("no repositories to watch")
        for slug in repos:
            owner, _, name = slug.partition("/")
            if not owner or not name or "/" in name:
                raise ValueError(f"not an owner/name slug: {slug!r}")
        if max_pages < 1:
            raise ValueError(f"max_pages must be at least 1: {max_pages}")
        self.repos: list[str] = list(repos)
        self.read: Reader = read
        self.spec: checks.Machinery = spec
        self.flag_labels: tuple[str, ...] = tuple(flag_labels)
        self.label: Callable[[str], str] = label
        self.query: str = query.pr_query(updaters, page=page)
        self.n_updaters: int = len(updaters)
        self.max_pages: int = max_pages
        self.queue: dict[str, bool] = {slug: bool(self_updating(slug)) for slug in self.repos}
        #: (slug, PR number) -> (the head said at, the kinds said there)
        self.said: dict[tuple[str, int], tuple[str, set[str]]] = {}
        self.open: dict[str, set[int]] = {}
        self.blind: set[str] = set()

    def _blind(self, slug: str, why: str) -> list[Event]:
        first = slug not in self.blind
        self.blind.add(slug)
        return [Event("BLIND", self.label(slug), detail=why or "no data")] if first else []

    def _fetch(self, slug: str) -> tuple[Mapping[str, Any], list[Mapping[str, Any]], int, bool] | str:
        """(the first page's repository node, every PR node, totalCount, more pages left), or why not."""
        owner, _, name = slug.partition("/")
        first: Mapping[str, Any] = {}
        nodes: list[Mapping[str, Any]] = []
        total, more, cursor = 0, False, ""
        for _ in range(self.max_pages):
            data, why = self.read(self.query, o=owner, n=name, **({"after": cursor} if cursor else {}))
            repo = _dict(_dict(data).get("repository"))
            if not repo:
                return why or "no data"  # one failed page fails the read: never half a list
            first = first or repo
            prs = _dict(repo.get("pullRequests"))
            nodes += _nodes(prs)
            total = int(prs.get("totalCount") or 0)
            info = _dict(prs.get("pageInfo"))
            cursor = str(info.get("endCursor") or "")
            more = bool(info.get("hasNextPage")) and bool(cursor)
            if not more:
                break
        return first, nodes, total, more

    def _say(self, slug: str, ev: Event) -> bool:
        assert ev.number is not None  # events() always numbers a PR's event
        sha = ev.sha or ""
        head, kinds = self.said.get((slug, ev.number), ("", set()))
        if head != sha:
            head, kinds = sha, set()
            self.said[slug, ev.number] = (head, kinds)
        if ev.kind in kinds:
            return False
        kinds.add(ev.kind)
        return True

    def _repo(self, slug: str) -> list[Event]:
        got = self._fetch(slug)
        if isinstance(got, str):
            return self._blind(slug, got)
        repo, nodes, total, more = got
        truncated = more or total > len(nodes)
        label = self.label(slug)
        updating = self.queue[slug] or any(repo.get(f"{query.UPDATER_ALIAS}{i}") for i in range(self.n_updaters))
        out: list[Event] = []
        now: set[int] = set()
        for pr in nodes:
            num = int(pr["number"])
            now.add(num)  # a draft is still open: turning one into a draft is not GONE
            if pr.get("isDraft"):
                continue
            evs = events(label, pr, self_updating=updating, spec=self.spec, flag_labels=self.flag_labels)
            out += [ev for ev in evs if self._say(slug, ev)]
        if truncated:
            # a partial list must not claim GONE: carry the last full read, plus what this one saw
            out += self._blind(slug, f"open PR list truncated: {len(nodes)} of {total} read")
            self.open[slug] = self.open.get(slug, set()) | now
            return out
        self.blind.discard(slug)
        if slug in self.open:
            for gone in sorted(self.open[slug] - now):
                out.append(Event("GONE", label, gone))
                self.said.pop((slug, gone), None)
        self.open[slug] = now
        return out

    def tick(self) -> list[Event]:
        """Read every repository once.

        Returns:
            The events not said before, in repository order. `blind` names the repositories this
            tick (or an earlier one in the same streak) could not read in full.
        """
        out: list[Event] = []
        for slug in self.repos:
            out += self._repo(slug)
        return out
