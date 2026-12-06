"""The query text, the gh reader's answers, and the command's exit codes."""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
import warnings
from typing import Any

import pytest

from pr_events import cli, gh, query

from ._shapes import Script, pr, repo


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
    assert f"first:{query.PR_PAGE}){{totalCount" in q
    assert query.CHECK_FRAGMENT in q
    assert _balanced(query.pr_query())
    assert "updater" not in query.pr_query()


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


@pytest.mark.parametrize("argv", [[], ["--repos", ","], ["--repos", "nope"], ["--repos", "o/a", "--updater", "x"]])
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
