"""The account-wide search read and STALE: a still PR is said, a moving one is not, a working queue holds.

The clock is a list the test advances. The guards are proven in both directions: each holds on the
real engine, and fails under the mutant that removes it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from pr_events import checks, engine, stale
from pr_events.engine import Watch
from pr_events.stale import Stale

from ._shapes import Script, pr, run, search

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

T0 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
Q = "is:open is:pr user:o"


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def ago(hours: float) -> str:
    return iso(T0 - timedelta(hours=hours))


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


def green(name: str = "unit", hours: float = 2.0) -> dict[str, Any]:
    node = run(name, "SUCCESS")
    node["completedAt"] = ago(hours)
    return node


def queue_check(status: str = "IN_PROGRESS", conclusion: str | None = None) -> dict[str, Any]:
    return run("Mergify Merge Queue", conclusion, app="mergify", status=status)


def parked(num: int = 1, sha: str = "aaaaaaaa", slug: str = "o/a", **kw: Any) -> dict[str, Any]:
    """A person's green PR, made, pushed and checked two hours before T0."""
    base: dict[str, Any] = {"created": ago(3), "committed": ago(2), "checks": [green()], "slug": slug}
    return pr(num, sha, **(base | kw))


def watch(
    steps: Sequence[Mapping[str, Any] | str], clock: Clock, *, rules: Stale | None = None, **kw: Any
) -> tuple[Watch, Script]:
    script = Script({"search": list(steps)})
    w = Watch(
        [],
        script,
        lambda s: s == "o/q",
        search=Q,
        label=lambda s: s.split("/")[1],
        stale=rules or Stale(bots=frozenset({"renovate"})),
        clock=clock,
        **kw,
    )
    return w, script


def lines(w: Watch) -> list[str]:
    return [str(e) for e in w.tick()]


# -- the search read ----------------------------------------------------------------------------------


def test_one_search_read_covers_every_repository() -> None:
    hits = search(pr(1, "11111111", fails=["unit"], slug="o/a"), pr(2, "22222222", mss="BEHIND", slug="o/b"))
    w, script = watch([hits], Clock())
    assert lines(w) == [
        "RED a#1 @11111111 BLOCKED fail=unit",
        "BEHIND b#2 @22222222 BEHIND (nothing updates this repo's branches)",
    ]
    assert script.calls == [{"q": Q}]
    assert w.reads == 1
    assert "search(query:$q,type:ISSUE" in w.query


def test_a_repository_whose_last_pr_closed_says_gone() -> None:
    w, _ = watch(
        [search(pr(1, "11111111", slug="o/a"), pr(2, "22222222", slug="o/b")), search(pr(2, "22222222", slug="o/b"))],
        Clock(),
    )
    assert lines(w) == []
    assert lines(w) == ["GONE a#1"]
    assert w.open == {"o/b": {2}}


def test_a_failed_search_is_blind_once_and_never_gone() -> None:
    hits = search(pr(1, "11111111", slug="o/a"))
    w, _ = watch([hits, "HTTP 502", "HTTP 502", search()], Clock())
    assert lines(w) == []
    assert lines(w) == ["BLIND search: HTTP 502"]
    assert lines(w) == []
    assert w.open == {"o/a": {1}}
    assert lines(w) == ["GONE a#1"]
    assert w.blind == set()


def test_a_truncated_search_is_blind_and_carries() -> None:
    w, _ = watch([search(pr(1, "11111111", slug="o/a")), search(pr(2, "22222222", slug="o/b"), total=9)], Clock())
    assert lines(w) == []
    assert lines(w) == ["BLIND search: search truncated: 1 of 9 read"]
    assert w.open == {"o/a": {1}, "o/b": {2}}


def test_the_search_follows_its_cursor() -> None:
    pages = [search(pr(1, "11111111", slug="o/a"), total=2, after="c1"), search(pr(2, "22222222", slug="o/a"), total=2)]
    w, script = watch(pages, Clock(), page=1)
    assert lines(w) == []
    assert [c.get("after") for c in script.calls] == [None, "c1"]
    assert w.open == {"o/a": {1, 2}}


def test_a_hit_that_is_no_pr_or_names_no_repository_is_skipped() -> None:
    w, _ = watch([search({}, pr(1, "11111111", fails=["u"]), total=2)], Clock())
    assert lines(w) == []
    assert w.open == {}


def test_the_predicate_is_asked_once_per_repository_seen_and_a_probe_silences_behind() -> None:
    asked: list[str] = []

    def ask(slug: str) -> bool:
        asked.append(slug)
        return slug == "o/q"

    probed = pr(3, "33333333", mss="BEHIND", slug="o/p")
    probed["repository"]["updater0"] = {"__typename": "Blob"}
    hits = search(pr(1, "11111111", mss="BEHIND", slug="o/q"), pr(2, "22222222", mss="BEHIND", slug="o/b"), probed)
    w = Watch([], Script({"search": [hits, hits]}), ask, search=Q, stale=None)
    assert [str(e) for e in w.tick()] == ["BEHIND o/b#2 @22222222 BEHIND (nothing updates this repo's branches)"]
    w.tick()
    assert asked == ["o/b", "o/p", "o/q"]


def test_usage_names_the_reads_and_the_rate() -> None:
    w = Watch(
        [],
        lambda q, /, **v: ({"search": search(), "rateLimit": {"cost": 1, "remaining": 4990}}, ""),
        lambda s: False,
        search=Q,
    )
    assert w.usage() == "reads=0 cost=? remaining=? reset=?"
    w.tick()
    w.tick()
    assert w.usage() == "reads=2 cost=1 remaining=4990 reset=?"


def test_repos_and_search_together_are_refused() -> None:
    with pytest.raises(ValueError, match="not both"):
        Watch(["o/a"], Script({}), lambda s: False, search=Q)


# -- STALE ----------------------------------------------------------------------------------------------


def test_a_pr_parked_before_the_watch_started_is_stale_on_the_first_read() -> None:
    w, _ = watch([search(parked())], Clock())
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED GREEN still 2.0h: every check passed and nothing has landed it"]


def guard_once(clock: Clock) -> bool:
    w, _ = watch([search(parked())] * 3, clock)
    first, second = lines(w), lines(w)
    return len(first) == 1 and second == []


def test_stale_is_said_once_per_verdict() -> None:
    assert guard_once(Clock())


def test_stale_is_said_again_after_restate_and_on_a_new_verdict() -> None:
    clock = Clock()
    verdicts = iter(["HELD", "HELD", "HELD", "RED_HEAD", "HELD"])

    def why(label: str, p: Mapping[str, Any]) -> tuple[str, str]:
        return next(verdicts), ""

    w, _ = watch([search(parked())] * 5, clock, rules=Stale(verdict=why))
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED HELD still 2.0h"]
    clock.advance(60)
    assert lines(w) == []
    clock.advance(180)  # 4h after the first STALE
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED HELD still 6.0h"]
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED RED_HEAD still 6.0h"]
    assert lines(w) == []  # HELD was said in this streak, and 4h have not passed


def guard_moving(clock: Clock) -> bool:
    """A push is progress: the new head is not stale until it sits for `after`."""
    w, _ = watch([search(parked()), search(parked(sha="bbbbbbbb")), search(parked(sha="bbbbbbbb"))], clock)
    lines(w)
    clock.advance(1)
    pushed = lines(w)
    clock.advance(60)
    return pushed == [] and lines(w) == [
        "STALE a#1 @bbbbbbbb BLOCKED GREEN still 1.0h: every check passed and nothing has landed it"
    ]


def test_a_push_restarts_the_clock() -> None:
    assert guard_moving(Clock())


def test_a_young_pr_and_checks_that_just_finished_are_not_stale() -> None:
    young = parked(created=ago(0.5), committed=ago(0.5), checks=[green(hours=0.5)])
    rerun = parked(checks=[green(hours=0.1)])
    w, _ = watch([search(young, rerun | {"number": 2})], Clock())
    assert lines(w) == []


def test_merge_state_churn_is_not_progress() -> None:
    clock = Clock()
    w, _ = watch([search(parked()), search(parked(mss="UNSTABLE")), search(parked(mss="CLEAN"))], clock)
    lines(w)
    assert lines(w) == []
    clock.advance(240)
    assert lines(w) == ["STALE a#1 @aaaaaaaa CLEAN GREEN still 6.0h: every check passed and nothing has landed it"]


def guard_bot(clock: Clock) -> bool:
    """A bot's own re-push is not progress: a held update stays stale across its rebases."""
    steps = [
        search(parked(login="renovate[bot]", sha=c * 8, committed=iso(T0), checks=[green(hours=0)])) for c in "abc"
    ]
    w, _ = watch(steps, clock)
    said = lines(w)
    clock.advance(30)
    lines(w)
    return (
        said == ["STALE a#1 @aaaaaaaa BLOCKED GREEN still 3.0h: every check passed and nothing has landed it"]
        and lines(w) == []
    )


def test_a_bot_rebasing_its_own_branch_is_still_stale() -> None:
    assert guard_bot(Clock())


def test_a_label_on_a_bot_pr_is_progress() -> None:
    clock = Clock()
    bot = "app/renovate"
    w, _ = watch([search(parked(login=bot)), search(parked(labels=["ok"], login=bot))], clock)
    assert len(lines(w)) == 1
    assert lines(w) == []
    assert w.stale_said == {}


def guard_queue(clock: Clock) -> bool:
    """A PR a moving queue carries is not stale; once its batches stop, it is."""
    waiting = parked(2, "cccccccc", checks=[green(), queue_check()])
    named = parked(3, "dddddddd")
    batch = pr(
        9,
        "99999999",
        draft=True,
        ref="mergify/merge-queue/x",
        title="merge queue: checking #3",
        slug="o/a",
        created=ago(0.2),
    )
    w, _ = watch([search(waiting, named, batch)] * 2, clock)
    held = lines(w)
    clock.advance(60)
    return held == [] and lines(w) == [
        "STALE a#2 @cccccccc BLOCKED QUEUED still 3.0h: a queue holds it, no batch moving",
        "STALE a#3 @dddddddd BLOCKED GREEN still 3.0h: every check passed and nothing has landed it",
    ]


def test_a_working_queue_holds_its_prs_and_a_stopped_one_does_not() -> None:
    assert guard_queue(Clock())


def test_drafts_and_batches_are_never_stale() -> None:
    hits = search(parked(draft=True), parked(2, ref="mergify/merge-queue/y", title="merge queue: #1"))
    w, _ = watch([hits], Clock())
    assert lines(w) == []


def test_no_rules_never_says_stale() -> None:
    w = Watch([], Script({"search": [search(parked())]}), lambda s: False, search=Q, stale=None)
    assert w.tick() == []


def test_gone_forgets_the_clock() -> None:
    w, _ = watch([search(parked()), search()], Clock())
    lines(w)
    assert lines(w) == ["GONE a#1"]
    assert w.since == {}
    assert w.stale_said == {}


def test_per_repository_reads_say_stale_too() -> None:
    p = parked()
    del p["repository"]
    w = Watch(
        ["o/a"], Script({"o/a": [{"pullRequests": {"totalCount": 1, "nodes": [p]}}]}), lambda s: False, clock=Clock()
    )
    assert [e.kind for e in w.tick()] == ["STALE"]


def test_an_undated_pr_starts_its_clock_when_first_seen() -> None:
    clock = Clock()
    w, _ = watch([search(pr(1, "11111111", slug="o/a"))] * 2, clock)
    assert lines(w) == []
    clock.advance(61)
    assert lines(w) == [
        "STALE a#1 @11111111 BLOCKED NO_CHECKS still 1.0h: no check of its own has reported at this head"
    ]


def guard_urgent(clock: Clock) -> bool:
    """A held PR pushed one minute ago is said at once; a non-urgent verdict on a young PR is not."""

    def why(label: str, p: Mapping[str, Any]) -> tuple[str, str]:
        return ("HELD", "bot update") if p["number"] == 1 else ("GREEN", "")

    young = ago(0.02)
    hits = search(
        parked(created=young, committed=young, checks=[]),
        parked(2, "bbbbbbbb", created=young, committed=young, checks=[]),
    )
    w, _ = watch([hits] * 2, clock, rules=Stale(verdict=why, urgent=frozenset({"HELD"})))
    first, second = lines(w), lines(w)
    return first == ["STALE a#1 @aaaaaaaa BLOCKED HELD still 1m: bot update"] and second == []


def test_an_urgent_verdict_is_said_at_first_sight_once() -> None:
    assert guard_urgent(Clock())


def test_an_urgent_pr_that_turns_ordinary_is_dropped_until_it_sits() -> None:
    clock = Clock()
    verdicts = iter(["HELD", "GREEN", "HELD"])

    def why(label: str, p: Mapping[str, Any]) -> tuple[str, str]:
        return next(verdicts), ""

    young = parked(created=ago(0.02), committed=ago(0.02), checks=[])
    w, _ = watch([search(young)] * 3, clock, rules=Stale(verdict=why, urgent=frozenset({"HELD"})))
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED HELD still 1m"]
    assert lines(w) == []
    assert w.stale_said == {}
    assert lines(w) == ["STALE a#1 @aaaaaaaa BLOCKED HELD still 1m"]


def test_the_board_is_every_open_pr_from_the_last_read() -> None:
    clock = Clock()
    bare = pr(5, "cccccccc", slug="o/b")
    bare.pop("createdAt", None)
    bare["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = None
    hits = search(
        parked(),
        pr(2, "bbbbbbbb", fails=["unit"], created=ago(26), slug="o/b"),
        parked(3, draft=True),
        parked(4, ref="mergify/merge-queue/x", title="merge queue: #1"),
        bare,
    )
    w, _ = watch([hits, search(parked())], clock)
    assert w.board() == []
    w.tick()
    clock.advance(30)
    assert [str(r) for r in w.board()] == [
        "a#1 GREEN age 3.5h moved 2.5h ago ci SUCCESS: every check passed and nothing has landed it",
        "a#3 DRAFT age 3.5h moved 2.5h ago ci SUCCESS",
        "a#4 BATCH age 3.5h moved 2.5h ago ci SUCCESS: merge queue: #1",
        "b#2 RED age 26.5h moved 26.5h ago ci FAILURE: fail=unit",
        "b#5 UNREADABLE age ? moved 30m ago ci NONE: check list unreadable, rollup ?",
    ]
    w.tick()
    assert [r.number for r in w.board()] == [1]


def test_the_board_without_a_clock_says_unknown() -> None:
    w = Watch([], Script({"search": [search(parked())]}), lambda s: False, search=Q, stale=None, clock=Clock())
    w.tick()
    assert [str(r) for r in w.board()] == [
        "o/a#1 GREEN age 3.0h moved ? ago ci SUCCESS: every check passed and nothing has landed it"
    ]


# -- each guard fails under the mutant that removes it --------------------------------------------------


def test_mutant_urgent_waits_like_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Stale.__post_init__

    def deaf(self: Stale) -> None:
        real(self)
        object.__setattr__(self, "urgent", frozenset())

    monkeypatch.setattr(Stale, "__post_init__", deaf)
    assert not guard_urgent(Clock())


def test_mutant_stale_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Watch, "_stale", lambda self, slug, prs, now: [])
    assert not guard_once(Clock())


def test_mutant_no_stale_dedup(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine.Watch._clock

    def forget(self: Watch, slug: str, prs: Sequence[Mapping[str, Any]], now: datetime) -> None:
        real(self, slug, prs, now)
        self.stale_said.clear()

    monkeypatch.setattr(Watch, "_clock", forget)
    assert not guard_once(Clock())


def test_mutant_a_push_is_not_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stale, "fingerprint", lambda p, *, bot: ())
    assert not guard_moving(Clock())


def test_mutant_bots_are_people(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Stale, "is_bot", lambda self, p: False)
    assert not guard_bot(Clock())


def test_mutant_queue_holds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Watch, "_held_by_queue", lambda self, p, moving: False)
    assert not guard_queue(Clock())


# -- the pieces -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("node", "want"),
    [
        (pr(1, "a", fails=["u"], total=9), ("UNREADABLE", "check list unreadable, rollup FAILURE")),
        (pr(1, "a", fails=["u", "l"], mergeable="CONFLICTING"), ("RED", "fail=l,u")),
        (pr(1, "a", mergeable="CONFLICTING", checks=[green()]), ("CONFLICT", "merge the base in and resolve it")),
        (pr(1, "a", checks=[run("unit", None, status="IN_PROGRESS"), queue_check()]), ("PENDING", "running=unit")),
        (pr(1, "a", checks=[queue_check()]), ("QUEUED", "a queue holds it, no batch moving")),
        (pr(1, "a"), ("NO_CHECKS", "no check of its own has reported at this head")),
        (
            pr(1, "a", checks=[green(), queue_check("COMPLETED", "NEUTRAL")]),
            ("GREEN", "every check passed and nothing has landed it"),
        ),
    ],
)
def test_the_default_verdict(node: dict[str, Any], want: tuple[str, str]) -> None:
    assert stale.summary("r", node, checks.DEFAULT) == want


def test_a_rollup_with_no_state_reads_as_unknown() -> None:
    node = pr(1, "a", total=9)
    node["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"] = None
    assert stale.summary("r", node) == ("UNREADABLE", "check list unreadable, rollup ?")


@pytest.mark.parametrize(("minutes", "text"), [(45, "45m"), (96, "1.6h"), (47 * 60, "47.0h"), (3 * 1440, "3.0d")])
def test_age_text(minutes: float, text: str) -> None:
    assert stale.age_text(timedelta(minutes=minutes)) == text


def test_author_and_seed() -> None:
    assert stale.author({"author": {"login": "App/Renovate"}}) == "renovate"
    assert stale.author({"author": None}) == ""
    assert stale.seed({"createdAt": "2026-01-10T10:00:00"}, bot=True) is None  # no zone is no time
    assert stale.seed({"createdAt": "nonsense"}, bot=False) is None
    assert stale.batch_numbers({"title": "merge queue: checking #12 + #4 on main (abc#)"}) == {12, 4}


@pytest.mark.parametrize(
    ("after", "restate"), [(timedelta(0), timedelta(hours=1)), (timedelta(hours=1), timedelta(minutes=-1))]
)
def test_bad_rules_are_refused(after: timedelta, restate: timedelta) -> None:
    with pytest.raises(ValueError, match="positive"):
        Stale(after=after, restate=restate)


def test_rules_normalise_bots_and_heads() -> None:
    rules = Stale(bots=frozenset({"Dependabot[bot]"}), batch_heads=())
    assert rules.bots == frozenset({"dependabot"})
    assert not rules.is_batch({"headRefName": "mergify/merge-queue/x"})
