"""The JUDGING half of the column watch: pure functions from gathered evidence to one `Probe`.

No session, no SQL, no module state read at call time, so the ladder's ORDER is read in one place
and tested without a database. The gathering (`column_watch.probe`, `column_watch.producers`) hands
this module a `Findings`; the words each rung says are a `Wording` the caller may replace, so a
host's remediation hints (which file holds its allow list, what its history taught it) stay its own.

THE ORDER IS THE CONTRACT, and it is not alphabetical:

    DOWN          dead columns (every other DOWN state rides along in the same sentence)
                  > a closed era that carries rows again > a not-written declaration that no
                  longer holds > a watched table that does not exist > an allow-list entry that
                  suppresses nothing > a stale scope-backlog entry > a table with rows and no
                  scope decision > a producer value nobody declared
    INSUFFICIENT  a declared producer with zero rows > a table this role cannot read
                  > every table under the row floor
    OK            the line says how much of its silence was DECIDED (suppressed, not written by
                  construction, closed) and what it did not look at (scope backlog, thin tables)

Every did-not-look state is INSUFFICIENT and never a quiet OK; a declaration that stopped being
true is DOWN, because a suppression nobody revisits hides the next regression of that column.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from platform_kit.watch.spec import Probe, Status

#: the key a presence read stores its (floor-capped) row count under; never a column name
ROWS = "__rows__"

#: how many names a capped list shows before `+N more`, and how many a ride-along clause shows
_SHOW = 8
_ALSO_SHOW = 4


@dataclass(frozen=True)
class Window:
    """The look-back the probe judges over, and the row floor below which nothing is judged.

    Attributes:
        days: the window, in days, a column must carry a value within.
        min_rows: the rows a table (or one producer) needs in the window before any column on it
            is judged; below it the table is THIN, which is no evidence either way.
    """

    days: int
    min_rows: int

    def __post_init__(self) -> None:
        if self.days <= 0 or self.min_rows <= 0:
            raise ValueError(f"a column watch needs a positive window and floor, got {self}")


#: the ride-along labels a host's `Wording.also` falls back to, key by key
DEFAULT_ALSO: Mapping[str, str] = MappingProxyType(
    {
        "absent": "watched table(s) do not exist",
        "unreadable": "watched table(s) unreadable by this role",
        "undeclared": "table(s) carry a producer value nobody declared",
        "unseen": "declared producer(s) have ZERO rows in the window and were not judged",
        "stale_allow": "allow-list entr(y/ies) no longer suppress anything",
        "reopened": "CLOSED era(s) carry rows after their end",
        "contradicted": "not-written declaration(s) no longer hold",
    }
)


def _default_also() -> dict[str, str]:
    return dict(DEFAULT_ALSO)


@dataclass(frozen=True, eq=False)
class Wording:
    """The sentence each rung says. Each template is `str.format`-ed with `n` (how many), `shown`
    (the names, capped as the rung caps them), `days` and `min_rows`.

    The defaults are complete and generic. A host replaces them to name ITS declarations (the file
    that holds its allow list, the incident that taught it the rule) -- the ladder and the list
    formatting stay the library's, so two hosts cannot drift into two orders.

    Attributes:
        dead: columns with rows and no values (the headline finding).
        reopened: closed producer eras that carry rows after their end.
        contradicted: not-written declarations a producer now writes, or that name nothing.
        absent: watched tables that do not exist.
        stale_allow: allow-list entries that suppress nothing.
        stale_backlog: scope-backlog entries that no longer apply.
        undecided: tables with rows and no scope decision.
        undeclared: tables carrying a producer value nobody declared.
        unseen: declared producers with zero rows in the window (INSUFFICIENT).
        unreadable: tables that exist and yield no readable value column (INSUFFICIENT).
        all_thin: every watched table under the floor (INSUFFICIENT).
        ok_allowed: the OK line's clause for suppressed columns.
        also: per finding kind, the label its ride-along clause carries on a dead-column sentence;
            a kind the host leaves out keeps its `DEFAULT_ALSO` label.

    A configuration object: compared and hashed by identity (`eq=False`), since it holds a mapping.
    """

    dead: str = (
        "{n} column(s) with rows but NO values in {days}d: {shown}. A column that is never "
        "non-NULL is a producer nobody wrote. Write the producer, or record the reason in the "
        "allow list (or, if the producer cannot write it by construction, declare it not written)."
    )
    reopened: str = (
        "{n} CLOSED producer era(s) carry rows AFTER their declared end: {shown}. The lane was "
        "retired on purpose; a row after it means a backfill ran forward or the feed was revived. "
        "If that was deliberate, delete the closure and declare the lane live; if not, find the writer."
    )
    contradicted: str = (
        "{n} not-written declaration(s) no longer hold: {shown}. Either the producer now WRITES a "
        "column its contract said it cannot (delete the declaration), or the key names a column or "
        "producer this probe never evaluates (a miss that excuses nothing)."
    )
    absent: str = "{n} watched table(s) DO NOT EXIST: {shown}. Fix the watch list, or create the table."
    stale_allow: str = (
        "{n} allow-list entr(y/ies) no longer suppress anything: {shown}. Either the column now "
        "carries values or it is not a value column this probe judges. Delete the entry -- a "
        "suppression nobody revisits hides the NEXT regression of that exact column."
    )
    stale_backlog: str = (
        "{n} scope-backlog entr(y/ies) no longer apply: {shown}. Each is now watched, excused by a "
        "recorded reason, or gone. Trim it from the backlog -- an entry that outlives its reason is "
        "the ack that never expires."
    )
    undecided: str = "{n} table(s) carry rows and have NO scope decision: {shown}. Watch it, or record why not."
    undeclared: str = (
        "{n} table(s) carry a producer value nobody declared: {shown}. Every per-producer read "
        "silently excludes it; the producer declaration is behind the writers."
    )
    unseen: str = (
        "{n} declared producer(s) have ZERO rows in the last {days}d and could not be judged: "
        "{shown}. If its lane is retired, declare it closed with its last day and reason; if it is "
        "live, its writer has stopped."
    )
    unreadable: str = (
        "{n} watched table(s) exist but yield no readable value column to this role: {shown}. "
        "Either a GRANT is missing for the probe's role, or every column is a skipped type. This is "
        "not a finding about the data -- the guard could not look."
    )
    all_thin: str = "fewer than {min_rows} rows in {days}d on every table"
    ok_allowed: str = "; {n} suppressed by the allow list"
    also: Mapping[str, str] = field(default_factory=_default_also)


@dataclass(frozen=True, eq=False)
class Findings:
    """What one run gathered, handed to `verdict`. Every list holds finding keys
    (`schema.table`, `schema.table.column` or a `partition_key`).

    Attributes:
        watched: every watched table -> its window timestamp column.
        dead: columns with rows and no values, not suppressed.
        absent: watched tables that do not exist.
        unreadable: watched tables that exist and yield no value column to this role.
        undeclared: `table[producer column]` for a table carrying an undeclared producer value.
        unseen: declared producers with zero rows in the window.
        thin: watched tables under the row floor.
        thin_parts: declared producers under the floor but above zero.
        allowed: dead columns an allow-list entry suppressed.
        stale_allow: allow-list entries that suppress nothing (cleared, or phantom).
        reopened: closed eras that carry rows after their end.
        contradicted: not-written declarations that no longer hold.
        scope: the scope reader's verdict (`stale_backlog`, `undecided`, `n_backlog`), or None
            when the caller reads no scope.

    Compared and hashed by identity (`eq=False`): it holds mappings.
    """

    watched: Mapping[str, str]
    dead: Sequence[str] = ()
    absent: Sequence[str] = ()
    unreadable: Sequence[str] = ()
    undeclared: Sequence[str] = ()
    unseen: Sequence[str] = ()
    thin: Sequence[str] = ()
    thin_parts: Sequence[str] = ()
    allowed: Sequence[str] = ()
    stale_allow: Sequence[str] = ()
    reopened: Sequence[str] = ()
    contradicted: Sequence[str] = ()
    scope: Mapping[str, Any] | None = None


def never_nonnull(counts: Mapping[str, int], tcol: str, min_rows: int) -> list[str]:
    """The columns with rows but no values; `[]` when the window is too thin to judge.

    Args:
        counts: a presence read: `{ROWS: n, column: 0-or-more, ...}`.
        tcol: the window timestamp column, never judged.
        min_rows: the row floor.

    Returns:
        The columns whose presence is zero, in `counts` order.
    """
    if int(counts.get(ROWS, 0)) < min_rows:
        return []
    return [c for c, v in counts.items() if c not in (ROWS, tcol) and int(v) == 0]


def classify_suppressions(
    keys: Sequence[str] | set[str],
    judged: Mapping[str, set[str]],
    still_dead: Sequence[str] | set[str],
    judged_parts: Sequence[str] | set[str],
    declared_parts: Sequence[str] | set[str],
) -> dict[str, list[str]]:
    """Split declarations into `stale`, `phantom` and `unjudged` against what THIS RUN judged.

    stale: the table cleared the floor, the column was judged, and it is NOT dead any more -- the
    declaration has outlived its reason. phantom: the table was judged but this column is not one
    of its value columns (or, for a producer key, the producer is not declared for it) -- the
    lookup is a miss and the entry excuses nothing. unjudged: no evidence either way (thin, absent,
    unreadable, not watched, or a declared producer under its own floor); reporting it as cleared
    would delete a suppression because nobody could look.

    A producer-scoped key (`schema.table.column@pcol=value`) is judged by the per-producer pass
    alone: `judged_parts` are the keys it evaluated, `declared_parts` the keys it could have.

    Args:
        keys: the declaration keys (an allow list, or the not-written keys).
        judged: table -> the value columns this run judged on it.
        still_dead: the keys this run found dead (suppressed or excluded).
        judged_parts: producer keys the per-producer pass evaluated.
        declared_parts: producer keys it was capable of evaluating.

    Returns:
        `{"stale": [...], "phantom": [...], "unjudged": [...]}`, each sorted.
    """
    dead_set, parts, declared = set(still_dead), set(judged_parts), set(declared_parts)
    out: dict[str, list[str]] = {"stale": [], "phantom": [], "unjudged": []}
    for key in keys:
        head, sep, _ = key.partition("@")
        schema, tbl, col = head.split(".", 2)
        table = f"{schema}.{tbl}"
        if sep:
            bucket = _classify_part(key, table, parts=parts, declared=declared, dead=dead_set, judged=judged)
            if bucket is not None:
                out[bucket].append(key)
            continue
        if table not in judged:
            out["unjudged"].append(key)
        elif col not in judged[table]:
            out["phantom"].append(key)
        elif key not in dead_set:
            out["stale"].append(key)
    return {k: sorted(v) for k, v in out.items()}


def _classify_part(
    key: str, table: str, *, parts: set[str], declared: set[str], dead: set[str], judged: Mapping[str, set[str]]
) -> str | None:
    """The bucket of a producer-scoped key; None when it was judged and still holds."""
    if key in parts:
        return "stale" if key not in dead else None
    if key in declared:
        return "unjudged"  # declared and evaluable, but thin or unseen this window
    return "phantom" if table in judged else "unjudged"


def _capped(names: Sequence[str]) -> str:
    more = f" +{len(names) - _SHOW} more" if len(names) > _SHOW else ""
    return ", ".join(list(names)[:_SHOW]) + more


def _say(template: str, names: Sequence[str], shown: str, window: Window) -> str:
    return template.format(n=len(names), shown=shown, days=window.days, min_rows=window.min_rows)


def _ride_along(found: Findings, wording: Wording) -> str:
    pairs = (
        ("absent", found.absent),
        ("unreadable", found.unreadable),
        ("undeclared", found.undeclared),
        ("unseen", found.unseen),
        ("stale_allow", found.stale_allow),
        ("reopened", found.reopened),
        ("contradicted", found.contradicted),
    )
    return "".join(
        f" ALSO {len(v)} {wording.also.get(k, DEFAULT_ALSO[k])}: {', '.join(sorted(v)[:_ALSO_SHOW])}."
        for k, v in pairs
        if v
    )


def _scope_down(found: Findings, window: Window, wording: Wording) -> str | None:
    """A stale backlog entry first (the cheaper, certain fix), then a table nobody decided about."""
    scope = found.scope
    if scope is None:
        return None
    if stale := list(scope.get("stale_backlog") or ()):
        return _say(wording.stale_backlog, stale, _capped(stale), window)
    if undecided := list(scope.get("undecided") or ()):
        return _say(wording.undecided, undecided, _capped(undecided), window)
    return None


def _sorted_all(names: Sequence[str]) -> str:
    return ", ".join(sorted(names))


def _sorted_capped(names: Sequence[str]) -> str:
    return _capped(sorted(names))


def _down(found: Findings, window: Window, wording: Wording) -> str | None:
    """The DOWN tier, in order; None when nothing fires."""
    if found.dead:
        dead = list(found.dead)
        return _say(wording.dead, dead, _capped(dead), window) + _ride_along(found, wording)
    rungs: tuple[tuple[str, Sequence[str], Callable[[Sequence[str]], str]], ...] = (
        (wording.reopened, found.reopened, _sorted_all),
        (wording.contradicted, found.contradicted, _sorted_capped),
        (wording.absent, found.absent, _sorted_capped),
        (wording.stale_allow, found.stale_allow, _capped),
    )
    for template, names, show in rungs:
        if names:
            return _say(template, names, show(names), window)
    if (scoped := _scope_down(found, window, wording)) is not None:
        return scoped
    if found.undeclared:
        return _say(wording.undeclared, found.undeclared, _sorted_all(found.undeclared), window)
    return None


def _insufficient(found: Findings, window: Window, wording: Wording) -> str | None:
    """The DID-NOT-LOOK tier: the guard reporting the edge of its own reach, never a finding."""
    if found.unseen:
        return _say(wording.unseen, found.unseen, _sorted_all(found.unseen), window)
    if found.unreadable and not found.thin:
        return _say(wording.unreadable, found.unreadable, _sorted_capped(found.unreadable), window)
    if found.thin and len(found.thin) == len(found.watched):
        return _say(wording.all_thin, found.thin, "", window)
    return None


def _ok_line(metrics: Mapping[str, Any], found: Findings, window: Window, wording: Wording) -> str:
    judged = len(found.watched) - len(found.thin) - len(found.absent) - len(found.unreadable)
    line = f"every value column carries values in {window.days}d across {judged} table(s)"
    if metrics.get("partitioned"):
        line += f", {len(metrics['partitioned'])} of them per producer"
    if found.thin:
        line += f"; thin: {', '.join(found.thin)}"
    if found.thin_parts:
        line += f"; thin producer(s): {len(found.thin_parts)}"
    if found.allowed:
        line += _say(wording.ok_allowed, found.allowed, "", window)
    if metrics.get("excluded"):
        line += f"; {len(metrics['excluded'])} not written by construction"
    if metrics.get("closed_partitions"):
        line += f"; {len(metrics['closed_partitions'])} closed era(s) held shut"
    if found.scope is not None:
        backlog = found.scope.get("n_backlog")
        if backlog:
            line += f"; {backlog} table(s) not yet in scope"
        elif backlog is None:
            line += "; SCOPE COVERAGE UNKNOWN (catalog unreadable)"
    if found.unreadable:
        line += f"; unreadable: {', '.join(sorted(found.unreadable))}"
    return line


def verdict(metrics: dict[str, Any], found: Findings, *, window: Window, wording: Wording | None = None) -> Probe:
    """The status ladder over one run's findings (the module docstring states the order).

    Args:
        metrics: the evidence published with the verdict, returned on the `Probe` unchanged; the OK
            line reads its `partitioned`, `excluded` and `closed_partitions` entries.
        found: what the run gathered.
        window: the window and row floor the run judged over.
        wording: the sentences; None = the generic defaults.

    Returns:
        DOWN, INSUFFICIENT or OK, with the rung's sentence as `detail`.
    """
    words = wording or Wording()
    if (detail := _down(found, window, words)) is not None:
        return Probe(Status.DOWN, detail, metrics)
    if (detail := _insufficient(found, window, words)) is not None:
        return Probe(Status.INSUFFICIENT, detail, metrics)
    return Probe(Status.OK, _ok_line(metrics, found, window, words), metrics)
