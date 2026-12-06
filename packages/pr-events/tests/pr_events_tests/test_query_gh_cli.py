"""The query text, the gh reader's answers, and the command's exit codes."""

from __future__ import annotations

import io
import json
import runpy
import subprocess
import sys
import warnings
from typing import Any

import pytest

from pr_events import cli, gh, query

from ._shapes import Script, pr, repo, search


def _balanced(text: str) -> bool:
    depth = 0
    for c in text:
        depth += (c == "{") - (c == "}")
        if depth < 0:
            return False
    return depth == 0


def test_the_query_is_balanced_and_probes_each_updater() -> None:
    q = query.pr_query(["a.yml", "b.yaml"])
    assert _balanced(q)
    assert 'updater0:object(expression:"HEAD:.github/workflows/a.yml")' in q
    assert 'updater1:object(expression:"HEAD:.github/workflows/b.yaml")' in q
    assert f"first:{query.PR_PAGE},after:$after){{totalCount pageInfo{{hasNextPage endCursor}}" in q
    assert q.startswith("query($o:String!,$n:String!,$after:String){")
    assert query.CHECK_FRAGMENT in q
    assert _balanced(query.pr_query())
    assert "updater" not in query.pr_query()


def test_the_search_query_carries_the_same_pr_fields_and_probes_each_repository() -> None:
    q = query.search_query(["a.yml"], extra=["body"])
    assert _balanced(q)
    assert q.startswith("query($q:String!,$after:String){rateLimit{cost remaining resetAt} search(query:$q,type:ISSUE,")
    assert 'repository{nameWithOwner updater0:object(expression:"HEAD:.github/workflows/a.yml")' in q
    assert query.PR_FIELDS + "body " in q
    assert "committedDate statusCheckRollup" in q
    assert query.PR_FIELDS in query.pr_query()


@pytest.mark.parametrize("bad", ["body{x}", "a b", "", "1x"])
def test_an_extra_field_must_be_a_plain_name(bad: str) -> None:
    with pytest.raises(ValueError, match="not a plain field name"):
        query.search_query(extra=[bad])


@pytest.mark.parametrize("bad", ['x"){a}', "../x.yml", "x.txt", ""])
def test_a_spliced_name_must_be_a_workflow_file(bad: str) -> None:
    with pytest.raises(ValueError, match="not a workflow file name"):
        query.pr_query([bad])


# -- gh -------------------------------------------------------------------------------------------


def _fake_run(monkeypatch: pytest.MonkeyPatch, *, stdout: str = "", stderr: str = "", rc: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        assert kw["timeout"] > 0
        assert kw["check"] is False
        return subprocess.CompletedProcess(argv, rc, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_gh_reads_a_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch, stdout=json.dumps({"data": {"repository": {"x": 1}}}))
    assert gh.graphql("Q", o="own", n="123") == ({"repository": {"x": 1}}, "")
    # raw strings (-f): a repository named like a number stays a string
    assert calls == [["gh", "api", "graphql", "-f", "query=Q", "-f", "o=own", "-f", "n=123"]]


def test_gh_names_a_graphql_error(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"data": {"repository": None}, "errors": [{"message": "Could not resolve to a Repository"}]}
    _fake_run(monkeypatch, stdout=json.dumps(body), rc=1)
    assert gh.graphql("Q") == (None, "Could not resolve to a Repository")


def test_a_partial_answer_is_a_failed_read(monkeypatch: pytest.MonkeyPatch) -> None:
    # data beside errors: the field an error nulled would otherwise read as "no checks", never red
    body = {"data": {"repository": {"pullRequests": {}}}, "errors": [{"message": "timeout on statusCheckRollup"}]}
    for rc in (0, 1):
        _fake_run(monkeypatch, stdout=json.dumps(body), rc=rc)
        assert gh.graphql("Q") == (None, "timeout on statusCheckRollup")


def test_a_nonzero_exit_is_a_failed_read_whatever_stdout_says(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stdout=json.dumps({"data": {"repository": {"x": 1}}}), stderr="HTTP 502", rc=1)
    assert gh.graphql("Q") == (None, "HTTP 502")


@pytest.mark.parametrize(
    "stdout", ["not json", "[]", json.dumps({"data": {"repository": None}}), json.dumps({"data": 3})]
)
def test_an_answer_with_no_repository_is_a_failed_read(stdout: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stdout=stdout)
    assert gh.graphql("Q") == (None, "no repository or search in the response")


def test_a_search_answer_is_a_read(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stdout=json.dumps({"data": {"search": {"issueCount": 0}}}))
    assert gh.graphql("Q", q="is:pr") == ({"search": {"issueCount": 0}}, "")


def test_an_error_that_is_not_an_object_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stdout=json.dumps({"errors": ["plain words"]}), rc=1)
    assert gh.graphql("Q") == (None, "plain words")


def test_gh_names_an_error_with_no_message(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stdout=json.dumps({"errors": [{"type": "X"}]}), rc=1)
    assert gh.graphql("Q") == (None, "{'type': 'X'}")


def test_gh_keeps_its_own_words(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, stderr="HTTP 401: Bad credentials\n  (see docs)", rc=1)
    assert gh.graphql("Q") == (None, "HTTP 401: Bad credentials (see docs)")


def test_gh_silent_failure_names_the_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_run(monkeypatch, rc=4)
    assert gh.graphql("Q") == (None, "gh exited 4")


def test_gh_missing_or_slow(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(argv: list[str], **kw: Any) -> None:
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(subprocess, "run", missing)
    assert gh.reader(gh="nogh")("Q") == (None, "nogh not found")

    def slow(argv: list[str], **kw: Any) -> None:
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    assert gh.reader(timeout=1.5)("Q") == (None, "gh timed out after 1.5s")


# -- cli ------------------------------------------------------------------------------------------


def test_once_prints_every_current_event(capsys: pytest.CaptureFixture[str]) -> None:
    script = Script({"o/a": [repo(pr(1, "11111111", fails=["unit"], labels=["queued"]))]})
    assert cli.main(["--repos", "o/a", "--once", "--flag-label", "queued"], read=script) == 0
    assert capsys.readouterr().out == "RED o/a#1 @11111111 BLOCKED queued fail=unit\n"
    assert "updater0" not in "".join(script.calls[0])  # the read's variables are o and n only


def test_queue_repos_silence_behind(capsys: pytest.CaptureFixture[str]) -> None:
    steps = {"o/a": [repo(pr(1, "11111111", mss="BEHIND"))], "o/b": [repo(pr(2, "22222222", mss="BEHIND"))]}
    assert (
        cli.main(["--repos", "o/a, o/b", "--once", "--queue-repos", "o/a", "--updater", "x.yml"], read=Script(steps))
        == 0
    )
    assert capsys.readouterr().out.splitlines() == [
        "BEHIND o/b#2 @22222222 BEHIND (nothing updates this repo's branches)"
    ]


def test_the_loop_sleeps_between_reads_and_an_interrupt_is_exit_0(capsys: pytest.CaptureFixture[str]) -> None:
    script = Script({"o/a": [repo(), repo(), repo()]})
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        if len(slept) == 2:
            raise KeyboardInterrupt

    assert cli.main(["--repos", "o/a", "--interval", "5"], read=script, sleep=sleep) == 0
    assert slept == [5.0, 5.0]
    assert len(script.calls) == 2


def test_a_crash_is_said_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    def boom(query: str, /, **v: str) -> tuple[None, str]:
        raise RuntimeError("reader broke")

    assert cli.main(["--repos", "o/a", "--once"], read=boom) == 2
    assert capsys.readouterr().out == "BLIND pr-events crashed: RuntimeError: reader broke\n"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--repos", ","],
        ["--repos", "nope"],
        ["--repos", "o/a", "--updater", "x"],
        ["--repos", "o/a", "--page", "0"],
        ["--repos", "o/a", "--queue-repos", "o/typo"],
        ["--repos", "o/a", "--search", "q"],
    ],
)
def test_usage_errors_exit_2(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(argv, read=Script({})) == 2
    assert capsys.readouterr().out == ""


def test_help_is_exit_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    assert "--repos" in capsys.readouterr().out


@pytest.mark.parametrize("module", ["pr_events", "pr_events.cli"])
def test_running_the_module_runs_the_command(module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", [module, "--repos", "not-a-slug"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # runpy: the module is already imported
        with pytest.raises(SystemExit) as exc:
            runpy.run_module(module, run_name="__main__")
    assert exc.value.code == 2  # a usage error: never a silent 0


def test_importing_the_module_entry_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["pytest"])
    monkeypatch.delitem(sys.modules, "pr_events.__main__", raising=False)
    __import__("pr_events.__main__")


def test_a_queue_slug_the_watch_does_not_read_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--repos", "o/a", "--queue-repos", "o/a,o/typo,x/y"], read=Script({})) == 2
    assert capsys.readouterr().err == "pr-events: --queue-repos names a repository --repos does not: o/typo, x/y\n"


def test_queue_slugs_match_without_case(capsys: pytest.CaptureFixture[str]) -> None:
    script = Script({"Own/A": [repo(pr(1, "11111111", mss="BEHIND"))]})
    assert cli.main(["--repos", "Own/A", "--once", "--queue-repos", "own/a"], read=script) == 0
    assert capsys.readouterr().out == ""


def test_a_once_pass_that_stayed_blind_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    script = Script({"o/a": [repo(pr(1, "11111111", fails=["unit"]))], "o/b": ["HTTP 502"]})
    assert cli.main(["--repos", "o/a,o/b", "--once"], read=script) == 2
    assert capsys.readouterr().out.splitlines() == ["RED o/a#1 @11111111 BLOCKED fail=unit", "BLIND o/b: HTTP 502"]


def test_a_check_name_the_console_cannot_encode_is_escaped(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", out)
    script = Script({"o/a": [repo(pr(1, "11111111", fails=["unit \N{ROCKET}"]))]})
    assert cli.main(["--repos", "o/a", "--once"], read=script) == 0
    out.flush()
    assert raw.getvalue() == b"RED o/a#1 @11111111 BLOCKED fail=unit \\U0001f680\n"


def test_search_is_one_read_and_usage_goes_to_stderr_hourly(capsys: pytest.CaptureFixture[str]) -> None:
    hits = search(pr(1, "11111111", fails=["u"], slug="o/a"), pr(2, "22222222", slug="o/q", login="Bot"))
    clock = iter([0.0, 0.0, 10.0, 3700.0, 3700.0])
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        if len(slept) == 3:
            raise KeyboardInterrupt

    script = Script({"search": [hits, hits, hits]})
    argv = ["--search", " is:open is:pr user:o ", "--queue-repos", "o/q", "--bot", "bot", "--stale-after", "30"]
    assert cli.main(argv, read=script, sleep=sleep, monotonic=lambda: next(clock)) == 0
    got = capsys.readouterr()
    assert got.out == "RED o/a#1 @11111111 BLOCKED fail=u\n"
    assert got.err.splitlines() == [
        "pr-events usage: reads=1 cost=? remaining=? reset=?",
        "pr-events usage: reads=3 cost=? remaining=? reset=?",
    ]
    assert script.calls == [{"q": "is:open is:pr user:o"}] * 3


def test_no_stale_and_bad_stale_rules(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--search", "q", "--once", "--no-stale"], read=Script({"search": [search()]})) == 0
    assert cli.main(["--search", "q", "--stale-after", "0"], read=Script({})) == 2
    assert "positive" in capsys.readouterr().err


def test_a_stdout_with_no_reconfigure_still_prints(monkeypatch: pytest.MonkeyPatch) -> None:
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    assert cli.main(["--repos", "o/a", "--once"], read=Script({"o/a": [repo()]})) == 0
    assert out.getvalue() == ""


def test_board_prints_every_open_pr_once(capsys: pytest.CaptureFixture[str]) -> None:
    hits = search(pr(1, "11111111", fails=["unit"], slug="o/a"), pr(2, "22222222", slug="o/b"))
    assert cli.main(["--search", "q", "--board", "--urgent", "RED"], read=Script({"search": [hits]})) == 0
    got = capsys.readouterr()
    assert [line.split(" age ")[0] for line in got.out.splitlines()] == ["o/a#1 RED", "o/b#2 NO_CHECKS"]
    assert got.err.startswith("pr-events usage: reads=1")


def test_board_on_a_failed_read_is_blind(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--search", "q", "--board"], read=Script({"search": ["HTTP 502"]})) == 2
    assert capsys.readouterr().out == "BLIND search: HTTP 502\n"
