"""Reads in, events out: what each open pull request shows at its head, each said once per (PR, SHA).

Events (`Event.kind`):

- `RED`: the PR's OWN checks failed at its head (`checks.failing_names`: queue machinery is never
  the PR's red). When the per-check list cannot be read (truncated) and the rollup says FAILURE,
  it is RED with the list named unreadable: an unreadable list never reads as green.
- `CONFLICT`: `mergeable == CONFLICTING`; no queue resolves it.
- `BEHIND`: only where nothing updates the repository's branches (no queue, no updater workflow):
  there BEHIND is stuck. Where something does, BEHIND is the queue's normal state, and silent.
- `STALE`: a ready PR that has not moved for `stale.Stale.after` (`stale` says what moving is, and
  why a PR a working merge queue carries is not stale), with the verdict of why it sits. Said once
  per (PR, verdict) per still streak, and again after `Stale.restate`. A verdict in
  `Stale.urgent` (one only a person clears) is said at first sight, still or not.
- `GONE`: the PR left the open list (merged or closed).
- `BLIND`: a read failed (any page of it), or its list was still truncated after `max_pages`
  pages -- once per streak, with the reader's own words. A blind read carries its PRs from the last
  full read, so it never reads as every PR GONE.

A push is a new head and may say RED, CONFLICT or BEHIND again; the same head never does. A draft is
not watched (a merge queue's batch PRs are drafts: they are read only to see whether the queue moves).
The memory is one entry per open PR: a new head replaces its said kinds, GONE drops it.

Two ways to read (`Watch`):

- per repository (`repos`): one `query.pr_query` read per repository per tick; BLIND names it.
- one search (`search`, e.g. `is:open is:pr user:<owner>`): one `query.search_query` read per tick
  for every repository at once, whichever repositories the PRs are in -- there is no list to forget.
  BLIND names `search`.

`Watch.board()` is every open PR the last read saw, one `Row` each: its verdict, its age, how long
since it last moved (the same still clock STALE reads, seeded from the answer's own dates, so a
fresh `Watch` needs no stored state) and its check rollup.

`Watch` takes the reader, the "does something update this repository's branches" predicate and the
clock as arguments, so it runs against a fake as easily as against `gh`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pr_events import checks, query
from pr_events import stale as st
from pr_events._shape import dict_, head, nodes
from pr_events.query import Reader

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

__all__ = ["MAX_PAGES", "SEARCH_LABEL", "Event", "Kind", "Reader", "Row", "Watch", "events"]

Kind = Literal["RED", "CONFLICT", "BEHIND", "STALE", "GONE", "BLIND"]
#: The label a failed search read is BLIND under.
SEARCH_LABEL = "search"


@dataclass(frozen=True)
class Event:
    """One event, said once.

    Attributes:
        kind: what happened.
        repo: the repository's label (`Watch`'s `label`).
        number: the PR number; `None` for a BLIND read.
        sha: the head's first 8 hex digits (`?` unknown); `None` for GONE and BLIND.
        detail: the merge state and the event's evidence (failing checks, a verdict, the reader's words).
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


@dataclass(frozen=True)
class Row:
    """One open PR on the board (`Watch.board`).

    Attributes:
        repo: the repository's label.
        number: the PR number.
        verdict: why it sits (`Stale.verdict`, else `stale.summary`); DRAFT for a draft, BATCH for a
            merge queue's batch PR.
        detail: the verdict's evidence.
        age: since it was opened (`None`: undated).
        moved: since it last moved (`None`: no still clock, `Watch(stale=None)`).
        ci: its head's check rollup (`SUCCESS`, `FAILURE`, `PENDING`, ...; `NONE` without one).
    """

    repo: str
    number: int
    verdict: str
    detail: str
    age: timedelta | None
    moved: timedelta | None
    ci: str

    def __str__(self) -> str:
        def when(t: timedelta | None) -> str:
            return st.age_text(t) if t is not None else "?"

        line = (
            f"{self.repo}#{self.number} {self.verdict} age {when(self.age)} moved {when(self.moved)} ago ci {self.ci}"
        )
        return f"{line}: {self.detail}" if self.detail else line


def _tail(pr: Mapping[str, Any], flag_labels: Iterable[str]) -> str:
    labels = {str(n.get("name")) for n in nodes(pr.get("labels"))}
    return " ".join([str(pr.get("mergeStateStatus") or "?"), *(f for f in flag_labels if f in labels)])


def _sha(pr: Mapping[str, Any]) -> str:
    return str(head(pr).get("oid") or "?")[:8]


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
        pr: one PR node (`query.PR_FIELDS` + the head).
        self_updating: something merges the base into this repository's branches (BEHIND is silent).
        spec: which check runs are queue machinery.
        flag_labels: labels named in the detail when the PR carries them (a queue's `queued`).

    Returns:
        RED, CONFLICT and BEHIND, in that order, each when it holds.
    """
    commit = head(pr)
    sha = _sha(pr)
    mss = str(pr.get("mergeStateStatus") or "?")
    tail = _tail(pr, flag_labels)
    num = int(pr["number"])
    out: list[Event] = []
    fails = checks.failing_names(commit, spec)
    rollup = str(dict_(commit.get("statusCheckRollup")).get("state") or "").upper()
    if fails:
        out.append(Event("RED", repo, num, sha, f"{tail} fail={','.join(fails)}"))
    elif checks.rows(commit, spec) is None and rollup in checks.FAIL:
        out.append(Event("RED", repo, num, sha, f"{tail} fail=? (check list unreadable, rollup {rollup})"))
    if pr.get("mergeable") == "CONFLICTING":
        out.append(Event("CONFLICT", repo, num, sha, tail))
    if mss == "BEHIND" and not self_updating:
        out.append(Event("BEHIND", repo, num, sha, f"{tail} (nothing updates this repo's branches)"))
    return out


#: Pages one read follows before it is truncated (BLIND): `page` x this many open PRs.
MAX_PAGES = 10


def _now() -> datetime:
    return datetime.now(UTC)


Key = tuple[str, int]


class Watch:
    """The watch: `tick()` reads once and returns what is new.

    Args:
        repos: `owner/name` slugs, each read on its own (empty with `search`).
        read: the GraphQL reader (`gh.graphql`, or the caller's own retried one).
        self_updating: slug -> something updates this repository's PR branches (a merge queue).
            Asked once per repository, the first time it is seen. A repository whose updater workflow
            (`updaters`) is on its default branch counts as updating too, read on every tick.
        search: a GitHub search (`is:open is:pr user:<owner>`): ONE read per tick across every
            repository it matches, instead of `repos`.
        updaters: workflow file names that, present on the default branch, update PR branches.
        spec: which check runs are queue machinery.
        flag_labels: labels named in an event's detail when the PR carries them.
        label: slug -> the name an event shows (default: the slug).
        page: open PRs per read (`query.PR_PAGE`).
        max_pages: pages followed per read before the read is truncated.
        stale: when a still PR is STALE (`None`: never).
        extra: more scalar PullRequest fields to read (what a `stale.Verdict` needs, `body`).
        clock: now, timezone-aware.

    Attributes:
        reads: GraphQL reads made so far (each page is one).
        rate: the last answer's `rateLimit` (`cost`, `remaining`, `resetAt`), empty before one.
    """

    def __init__(
        self,
        repos: Sequence[str],
        read: Reader,
        self_updating: Callable[[str], bool],
        *,
        search: str = "",
        updaters: Sequence[str] = ("pr-autoupdate.yml",),
        spec: checks.Machinery = checks.DEFAULT,
        flag_labels: Sequence[str] = (),
        label: Callable[[str], str] = str,
        page: int = query.PR_PAGE,
        max_pages: int = MAX_PAGES,
        stale: st.Stale | None = st.Stale(),  # noqa: B008 -- frozen, so one shared default is safe
        extra: Sequence[str] = (),
        clock: Callable[[], datetime] = _now,
    ) -> None:
        if search and repos:
            raise ValueError("watch repos or a search, not both")
        if not search and not repos:
            raise ValueError("no repositories to watch")
        for slug in repos:
            owner, _, name = slug.partition("/")
            if not owner or not name or "/" in name:
                raise ValueError(f"not an owner/name slug: {slug!r}")
        if max_pages < 1:
            raise ValueError(f"max_pages must be at least 1: {max_pages}")
        self.repos: list[str] = list(repos)
        self.search: str = search
        self.read: Reader = read
        self.spec: checks.Machinery = spec
        self.flag_labels: tuple[str, ...] = tuple(flag_labels)
        self.label: Callable[[str], str] = label
        build = query.search_query if search else query.pr_query
        self.query: str = build(updaters, page=page, extra=extra)
        self.n_updaters: int = len(updaters)
        self.max_pages: int = max_pages
        self.stale: st.Stale | None = stale
        self.clock: Callable[[], datetime] = clock
        self._self_updating: Callable[[str], bool] = self_updating
        self.queue: dict[str, bool] = {slug: bool(self_updating(slug)) for slug in self.repos}
        #: (slug, PR number) -> (the head said at, the kinds said there)
        self.said: dict[Key, tuple[str, set[str]]] = {}
        #: (slug, PR number) -> (its fingerprint, when it last moved)
        self.since: dict[Key, tuple[tuple[object, ...], datetime]] = {}
        #: (slug, PR number) -> {verdict: when STALE said it} for the current still streak
        self.stale_said: dict[Key, dict[str, datetime]] = {}
        self.open: dict[str, set[int]] = {}
        #: (slug, PR number) -> its node from the last read that saw it (what `board` shows)
        self.last: dict[Key, Mapping[str, Any]] = {}
        self.blind: set[str] = set()
        self.reads: int = 0
        self.rate: Mapping[str, Any] = {}

    # -- reading ------------------------------------------------------------------------------------

    def _blind(self, slug: str, why: str) -> list[Event]:
        first = slug not in self.blind
        self.blind.add(slug)
        return (
            [Event("BLIND", self.label(slug) if slug != SEARCH_LABEL else slug, detail=why or "no data")]
            if first
            else []
        )

    def _pages(self, field: str, **variables: str) -> tuple[Mapping[str, Any], list[Mapping[str, Any]], str] | str:
        """(the first page's `field` node, every PR node, `"N of M read"` when the list is short), or why not."""
        first: Mapping[str, Any] = {}
        got: list[Mapping[str, Any]] = []
        total, raw, more, cursor = 0, 0, False, ""
        for _ in range(self.max_pages):
            data, why = self.read(self.query, **variables, **({"after": cursor} if cursor else {}))
            self.reads += 1
            self.rate = dict_(dict_(data).get("rateLimit")) or self.rate
            node = dict_(dict_(data).get(field))
            if not node:
                return why or "no data"  # one failed page fails the read: never half a list
            first = first or node
            conn = node if field == "search" else dict_(node.get("pullRequests"))
            page = nodes(conn)
            raw += len(page)
            got += [n for n in page if "number" in n]  # a search hit that is no PR is empty, and counted
            total = int(conn.get("issueCount" if field == "search" else "totalCount") or 0)
            info = dict_(conn.get("pageInfo"))
            cursor = str(info.get("endCursor") or "")
            more = bool(info.get("hasNextPage")) and bool(cursor)
            if not more:
                break
        return first, got, f"{raw} of {total} read" if more or total > raw else ""

    def _updating(self, slug: str, probed: Iterable[Mapping[str, Any]]) -> bool:
        if slug not in self.queue:
            self.queue[slug] = bool(self._self_updating(slug))
        return self.queue[slug] or any(
            r.get(f"{query.UPDATER_ALIAS}{i}") for r in probed for i in range(self.n_updaters)
        )

    # -- one repository's PRs -----------------------------------------------------------------------

    def _say(self, slug: str, ev: Event) -> bool:
        assert ev.number is not None  # events() always numbers a PR's event
        sha = ev.sha or ""
        head_, kinds = self.said.get((slug, ev.number), ("", set()))
        if head_ != sha:
            head_, kinds = sha, set()
            self.said[slug, ev.number] = (head_, kinds)
        if ev.kind in kinds:
            return False
        kinds.add(ev.kind)
        return True

    def _clock(self, slug: str, prs: Sequence[Mapping[str, Any]], now: datetime) -> None:
        """Move each PR's still clock: a new fingerprint is a move (now); a first sighting is seeded."""
        assert self.stale is not None
        for pr in prs:
            key = (slug, int(pr["number"]))
            bot = self.stale.is_bot(pr)
            fp = st.fingerprint(pr, bot=bot)
            prev = self.since.get(key)
            if prev is None:
                self.since[key] = (fp, min(st.seed(pr, bot=bot) or now, now))
            elif prev[0] != fp:
                self.since[key] = (fp, now)
                self.stale_said.pop(key, None)

    def _held_by_queue(self, pr: Mapping[str, Any], moving: Sequence[Mapping[str, Any]]) -> bool:
        if not moving:
            return False
        num = int(pr["number"])
        return st.queue_pending(pr, self.spec) or any(num in st.batch_numbers(b) for b in moving)

    def _stale(self, slug: str, prs: Sequence[Mapping[str, Any]], now: datetime) -> list[Event]:
        s = self.stale
        if s is None:
            return []
        self._clock(slug, prs, now)
        label = self.label(slug)

        def still(pr: Mapping[str, Any]) -> bool:
            return now - self.since[slug, int(pr["number"])][1] >= s.after

        moving = [b for b in prs if s.is_batch(b) and not still(b)]
        out: list[Event] = []
        for pr in prs:
            key = (slug, int(pr["number"]))
            sits = still(pr)
            if pr.get("isDraft") or s.is_batch(pr) or (not sits and not s.urgent) or self._held_by_queue(pr, moving):
                self.stale_said.pop(key, None)
                continue
            verdict, detail = self._verdict(label, pr)
            if not sits and verdict not in s.urgent:
                self.stale_said.pop(key, None)
                continue
            said = self.stale_said.setdefault(key, {})
            if verdict in said and now - max(said.values()) < s.restate:
                continue
            said[verdict] = now
            age = st.age_text(now - self.since[key][1])
            text = f"{_tail(pr, self.flag_labels)} {verdict} still {age}" + (f": {detail}" if detail else "")
            out.append(Event("STALE", label, key[1], _sha(pr), text))
        return out

    def _verdict(self, label: str, pr: Mapping[str, Any]) -> tuple[str, str]:
        s = self.stale
        return s.verdict(label, pr) if s is not None and s.verdict else st.summary(label, pr, self.spec)

    def _scan(self, slug: str, prs: Sequence[Mapping[str, Any]], updating: bool, now: datetime) -> list[Event]:
        label = self.label(slug)
        out: list[Event] = []
        for pr in prs:
            self.last[slug, int(pr["number"])] = pr
            if pr.get("isDraft"):
                continue
            evs = events(label, pr, self_updating=updating, spec=self.spec, flag_labels=self.flag_labels)
            out += [ev for ev in evs if self._say(slug, ev)]
        return out + self._stale(slug, prs, now)

    def _gone(self, slug: str, now_open: set[int]) -> list[Event]:
        out = []
        for gone in sorted(self.open.get(slug, set()) - now_open):
            out.append(Event("GONE", self.label(slug), gone))
            for memory in (self.said, self.since, self.stale_said, self.last):
                memory.pop((slug, gone), None)
        return out

    # -- the two reads ------------------------------------------------------------------------------

    def _repo(self, slug: str, now: datetime) -> list[Event]:
        owner, _, name = slug.partition("/")
        got = self._pages("repository", o=owner, n=name)
        if isinstance(got, str):
            return self._blind(slug, got)
        repo, prs, short = got
        out = self._scan(slug, prs, self._updating(slug, [repo]), now)
        now_open = {int(pr["number"]) for pr in prs}  # a draft is still open: drafting a PR is not GONE
        if short:
            # a partial list must not claim GONE: carry the last full read, plus what this one saw
            out += self._blind(slug, f"open PR list truncated: {short}")
            self.open[slug] = self.open.get(slug, set()) | now_open
            return out
        self.blind.discard(slug)
        out += self._gone(slug, now_open)
        self.open[slug] = now_open
        return out

    def _searched(self, now: datetime) -> list[Event]:
        got = self._pages("search", q=self.search)
        if isinstance(got, str):
            return self._blind(SEARCH_LABEL, got)
        _, prs, short = got
        by_slug: dict[str, list[Mapping[str, Any]]] = {}
        for pr in prs:
            slug = str(dict_(pr.get("repository")).get("nameWithOwner") or "")
            if slug:
                by_slug.setdefault(slug, []).append(pr)
        out: list[Event] = []
        for slug in sorted(by_slug):
            repos = [dict_(pr.get("repository")) for pr in by_slug[slug]]
            out += self._scan(slug, by_slug[slug], self._updating(slug, repos), now)
        now_open = {slug: {int(pr["number"]) for pr in group} for slug, group in by_slug.items()}
        if short:
            out += self._blind(SEARCH_LABEL, f"search truncated: {short}")
            for slug, nums in now_open.items():
                self.open[slug] = self.open.get(slug, set()) | nums
            return out
        self.blind.discard(SEARCH_LABEL)
        for slug in sorted(self.open):
            out += self._gone(slug, now_open.get(slug, set()))
        self.open = now_open
        return out

    def tick(self) -> list[Event]:
        """Read once: every repository, or the one search.

        Returns:
            The events not said before, in repository order. `blind` names what this tick (or an
            earlier one in the same streak) could not read in full.
        """
        now = self.clock()
        if self.search:
            return self._searched(now)
        out: list[Event] = []
        for slug in self.repos:
            out += self._repo(slug, now)
        return out

    def board(self) -> list[Row]:
        """Every open PR the last read saw, one row each, in repository then number order.

        Returns:
            Its verdict (what STALE would say), age, time since it last moved, and check rollup. Empty
            before a read. A PR still open but unseen by a later truncated read keeps its last node.
        """
        now = self.clock()
        shape = self.stale or st.Stale()
        rows: list[Row] = []
        for slug, number in sorted(self.last):
            pr = self.last[slug, number]
            label = self.label(slug)
            if shape.is_batch(pr):
                verdict, detail = "BATCH", str(pr.get("title") or "")
            elif pr.get("isDraft"):
                verdict, detail = "DRAFT", ""
            else:
                verdict, detail = self._verdict(label, pr)
            opened = st.ts(pr.get("createdAt"))
            since = self.since.get((slug, number))
            ci = str(dict_(head(pr).get("statusCheckRollup")).get("state") or "NONE")
            rows.append(
                Row(
                    label,
                    number,
                    verdict,
                    detail,
                    now - opened if opened else None,
                    now - since[1] if since else None,
                    ci,
                )
            )
        return rows

    def usage(self) -> str:
        """What the reads have cost: `reads=N cost=C remaining=R reset=T` (`?` before an answer said)."""
        r = self.rate
        return (
            f"reads={self.reads} cost={r.get('cost', '?')} remaining={r.get('remaining', '?')} "
            f"reset={r.get('resetAt', '?')}"
        )
