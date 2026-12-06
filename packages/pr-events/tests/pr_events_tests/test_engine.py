"""The watch: each event once per (PR, head SHA), a queue's state is never news, a blind read is never GONE.

`ticks()` replays one five-read script over a queue repository (`o/q`, a merge queue lands it) and a
plain one (`o/plain`, nothing updates its branches). The guards are proven in both directions: each
holds on the real engine, and fails under the mutant that removes it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pr_events import checks, engine
from pr_events.engine import Event, Watch, events

from ._shapes import Script, pr, repo

if TYPE_CHECKING:
    from collections.abc import Callable


def _script() -> Script:
    q: list[dict[str, Any] | str] = [
        repo(
            pr(1, "aaaaaaaa", fails=["unit"]),
            pr(2, "bbbbbbbb", mss="DIRTY", mergeable="CONFLICTING"),
            pr(3, "cccccccc", mss="BEHIND"),
            pr(4, "dddddddd", machinery=["Mergify Merge Queue"]),
            pr(5, "eeeeeeee", fails=["unit"], draft=True),
        ),
        repo(
            pr(1, "aaaaaaaa", mss="BEHIND", fails=["unit"]),
            pr(2, "bbbbbbbb", mss="DIRTY", mergeable="CONFLICTING"),
        ),
        "HTTP 502",
        "HTTP 502",
        repo(pr(1, "ffffffff", fails=["unit"])),
    ]
    return Script({"o/q": q, "o/plain": [repo(pr(7, "77777777", mss="BEHIND"), updater0=None)] * 5})


def ticks(watch: Callable[[Script], Watch] | None = None) -> list[list[str]]:
    script = _script()
    w = (watch or _watch)(script)
    return [[str(e) for e in w.tick()] for _ in range(5)]


def _watch(script: Script) -> Watch:
    return Watch(["o/q", "o/plain"], script, lambda s: s == "o/q", label=lambda s: s.split("/")[1])


def starts(lines: list[str], *prefixes: str) -> bool:
    return any(x.startswith(prefixes) for x in lines)


# -- the twelve cases --------------------------------------------------------------------------------


def test_a_failing_own_check_is_red() -> None:
    t1 = ticks()[0]
    assert "RED q#1 @aaaaaaaa BLOCKED fail=unit" in t1


def test_conflicting_is_conflict() -> None:
    assert starts(ticks()[0], "CONFLICT q#2")


def test_behind_in_a_queue_repo_is_silent() -> None:
    assert not any("q#3" in x for x in ticks()[0])


def guard_machinery(t: list[list[str]]) -> bool:
    return not any("q#4" in x for x in t[0])


def test_a_queue_check_failing_alone_is_never_red() -> None:
    assert guard_machinery(ticks())


def test_a_draft_is_not_watched() -> None:
    assert not any("q#5" in x for x in ticks()[0])


def test_behind_where_nothing_updates_branches_is_said() -> None:
    assert starts(ticks()[0], "BEHIND plain#7 @77777777 BEHIND (nothing updates")


def guard_dedup(t: list[list[str]]) -> bool:
    return not starts(t[1], "RED q#1", "CONFLICT q#2", "BEHIND plain#7")


def test_a_state_flip_on_the_same_head_does_not_repeat_an_event() -> None:
    assert guard_dedup(ticks())


def test_a_pr_that_left_the_open_list_is_gone() -> None:
    t2 = ticks()[1]
    assert "GONE q#3" in t2
    assert "GONE q#4" in t2
    assert "GONE q#5" in t2


def test_a_failed_read_is_blind_once_per_streak() -> None:
    t = ticks()
    assert [x for x in t[2] if x.startswith("BLIND")] == ["BLIND q: HTTP 502"]
    assert not starts(t[3], "BLIND")


def guard_blind_carries(t: list[list[str]]) -> bool:
    return not starts(t[2] + t[3], "GONE q#") and "GONE q#2" in t[4]


def test_a_blind_repo_never_reads_as_every_pr_gone() -> None:
    assert guard_blind_carries(ticks())


def test_a_push_says_red_again() -> None:
    assert starts(ticks()[4], "RED q#1 @ffffffff")


def test_after_a_blind_streak_gone_compares_with_the_last_good_read() -> None:
    assert "GONE q#2" in ticks()[4]


# -- each guard fails under the mutant that removes it ----------------------------------------------


def test_mutant_machinery_as_red(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "machinery", lambda node, spec=checks.DEFAULT: "")
    assert not guard_machinery(ticks())


class _Forgetful(dict[tuple[str, int], tuple[str, set[str]]]):
    def get(self, key: object, default: Any = None) -> Any:
        return default


def test_mutant_no_dedup() -> None:
    def watch(script: Script) -> Watch:
        w = _watch(script)
        w.said = _Forgetful()
        return w

    assert not guard_dedup(ticks(watch))


def test_mutant_blind_forgets(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Watch._blind

    def forgets(self: Watch, slug: str, why: str) -> list[Event]:
        self.open.pop(slug, None)
        return real(self, slug, why)

    monkeypatch.setattr(Watch, "_blind", forgets)
    assert not guard_blind_carries(ticks())


def test_mutant_blind_reads_as_empty() -> None:
    def watch(script: Script) -> Watch:
        def empty_on_failure(query: str, /, **v: str) -> tuple[Any, str]:
            data, why = script(query, **v)
            return (data, why) if data else ({"repository": repo()}, "")

        return Watch(["o/q", "o/plain"], empty_on_failure, lambda s: s == "o/q", label=lambda s: s.split("/")[1])

    assert not guard_blind_carries(ticks(watch))


# -- the rest of the contract ------------------------------------------------------------------------


def test_an_updater_workflow_on_the_default_branch_silences_behind() -> None:
    script = Script({"o/p": [repo(pr(7, "77777777", mss="BEHIND"), updater0={"__typename": "Blob"})]})
    assert Watch(["o/p"], script, lambda s: False).tick() == []


def test_no_updaters_still_reads() -> None:
    script = Script({"o/p": [repo(pr(7, "77777777", mss="BEHIND"))]})
    assert [str(e) for e in Watch(["o/p"], script, lambda s: False, updaters=()).tick()] == [
        "BEHIND o/p#7 @77777777 BEHIND (nothing updates this repo's branches)"
    ]


def test_a_draft_is_still_open_so_drafting_a_pr_is_not_gone() -> None:
    script = Script({"o/p": [repo(pr(1, "11111111")), repo(pr(1, "11111111", draft=True))]})
    w = Watch(["o/p"], script, lambda s: False)
    assert w.tick() == []
    assert w.tick() == []


def test_a_truncated_open_list_is_blind_and_never_gone() -> None:
    script = Script(
        {
            "o/p": [
                repo(pr(1, "11111111"), pr(2, "22222222")),
                repo(pr(3, "33333333", fails=["unit"]), total=150),
                repo(pr(3, "33333333", fails=["unit"]), total=150),
                repo(pr(3, "33333333", fails=["unit"])),
            ]
        }
    )
    w = Watch(["o/p"], script, lambda s: False)
    assert w.tick() == []
    second = [str(e) for e in w.tick()]
    assert second == ["RED o/p#3 @33333333 BLOCKED fail=unit", "BLIND o/p: open PR list truncated: 1 of 150 read"]
    assert w.tick() == []  # the streak is said once
    assert [str(e) for e in w.tick()] == ["GONE o/p#1", "GONE o/p#2"]


def test_an_unreadable_check_list_with_a_failing_rollup_is_red() -> None:
    evs = events("r", pr(1, "11111111", fails=["unit"], total=150), self_updating=True)
    assert [str(e) for e in evs] == ["RED r#1 @11111111 BLOCKED fail=? (check list unreadable, rollup FAILURE)"]
    assert events("r", pr(1, "11111111", total=150, rollup="PENDING"), self_updating=True) == []


def test_flag_labels_are_named_in_the_detail() -> None:
    evs = events(
        "r", pr(1, "11111111", fails=["u"], labels=["queued", "x"]), self_updating=True, flag_labels=["queued"]
    )
    assert str(evs[0]) == "RED r#1 @11111111 BLOCKED queued fail=u"


def test_a_pr_with_no_head_reads_as_unknown() -> None:
    node = {"number": 9, "mergeable": "CONFLICTING", "commits": {"nodes": []}, "labels": None}
    assert [str(e) for e in events("r", node, self_updating=True)] == ["CONFLICT r#9 @? ?"]


def test_gone_forgets_the_pr_so_a_reopen_is_said_again() -> None:
    script = Script({"o/p": [repo(pr(1, "11111111", fails=["u"])), repo(), repo(pr(1, "11111111", fails=["u"]))]})
    w = Watch(["o/p"], script, lambda s: False)
    assert [e.kind for e in w.tick()] == ["RED"]
    assert [e.kind for e in w.tick()] == ["GONE"]
    assert [e.kind for e in w.tick()] == ["RED"]
    assert list(w.said) == [("o/p", 1)]


def test_a_reader_answering_no_repository_is_blind() -> None:
    w = Watch(["o/p"], lambda q, /, **v: ({"repository": None}, ""), lambda s: False)
    assert [str(e) for e in w.tick()] == ["BLIND o/p: no data"]


def test_the_predicate_is_asked_once_per_repository() -> None:
    asked: list[str] = []

    def ask(slug: str) -> bool:
        asked.append(slug)
        return False

    Watch(["o/a", "o/b"], Script({}), ask)
    assert asked == ["o/a", "o/b"]


@pytest.mark.parametrize("bad", [[], ["noslash"], ["/x"], ["o/"], ["o/a/b"]])
def test_bad_repos_are_refused(bad: list[str]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 -- the message is the slug's
        Watch(bad, Script({}), lambda s: False)


def test_event_strings() -> None:
    assert str(Event("BLIND", "r", detail="why")) == "BLIND r: why"
    assert str(Event("GONE", "r", 3)) == "GONE r#3"
    assert str(Event("CONFLICT", "r", 3, "abc", "")) == "CONFLICT r#3 @abc"
    assert engine.__all__ == ["MAX_PAGES", "SEARCH_LABEL", "Event", "Kind", "Reader", "Row", "Watch", "events"]


# -- paging and memory --------------------------------------------------------------------------------


def test_the_read_follows_the_cursor_and_gone_compares_every_page() -> None:
    script = Script(
        {
            "o/p": [
                repo(pr(1, "11111111"), total=3, after="c1"),
                repo(pr(2, "22222222"), total=3, after="c2"),
                repo(pr(3, "33333333", fails=["u"]), total=3),
                repo(pr(1, "11111111"), total=2, after="c1"),
                repo(pr(3, "33333333", fails=["u"]), total=2),
            ]
        }
    )
    w = Watch(["o/p"], script, lambda s: False, page=1)
    assert [str(e) for e in w.tick()] == ["RED o/p#3 @33333333 BLOCKED fail=u"]
    assert [c.get("after") for c in script.calls] == [None, "c1", "c2"]
    assert [str(e) for e in w.tick()] == ["GONE o/p#2"]
    assert "first:1," in w.query


def test_one_failed_page_fails_the_read_and_carries_the_prs() -> None:
    script = Script(
        {
            "o/p": [
                repo(pr(1, "11111111"), pr(2, "22222222")),
                repo(pr(1, "11111111"), total=2, after="c1"),
                "HTTP 502",
            ]
        }
    )
    w = Watch(["o/p"], script, lambda s: False)
    assert w.tick() == []
    assert [str(e) for e in w.tick()] == ["BLIND o/p: HTTP 502"]  # never half a list, never GONE o/p#2
    assert w.blind == {"o/p"}
    assert w.open["o/p"] == {1, 2}


def test_pages_past_max_pages_are_a_truncated_read() -> None:
    script = Script(
        {"o/p": [repo(pr(1, "11111111"), total=3, after="c1"), repo(pr(2, "22222222"), total=3, after="c2")]}
    )
    w = Watch(["o/p"], script, lambda s: False, max_pages=2)
    assert [str(e) for e in w.tick()] == ["BLIND o/p: open PR list truncated: 2 of 3 read"]
    assert len(script.calls) == 2


def test_a_next_page_with_no_cursor_ends_the_read() -> None:
    node = repo(pr(1, "11111111"))
    node["pullRequests"]["pageInfo"] = {"hasNextPage": True, "endCursor": None}
    script = Script({"o/p": [node]})
    w = Watch(["o/p"], script, lambda s: False)
    assert w.tick() == []
    assert len(script.calls) == 1
    assert w.blind == set()


def test_the_memory_is_one_entry_per_open_pr() -> None:
    heads = [repo(pr(1, sha * 8, fails=["u"])) for sha in "abcdef"]
    w = Watch(["o/p"], Script({"o/p": heads}), lambda s: False)
    for _ in heads:
        assert [e.kind for e in w.tick()] == ["RED"]  # each push is a new head, said again
    assert w.said == {("o/p", 1): ("f" * 8, {"RED"})}


@pytest.mark.parametrize(("page", "max_pages", "match"), [(50, 0, "max_pages"), (0, 1, "page"), (101, 1, "page")])
def test_bad_paging_is_refused(page: int, max_pages: int, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        Watch(["o/p"], Script({}), lambda s: False, page=page, max_pages=max_pages)
