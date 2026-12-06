"""Which checks are the queue's, and which failures are the PR's own."""

from __future__ import annotations

import re

import pytest

from pr_events import checks
from pr_events.checks import CheckRow, Machinery, failing_names, machinery, rows

from ._shapes import RULE, head, run, status

M_RULE = run(RULE, "FAILURE", app="mergify")
M_QUEUE = run("Mergify Merge Queue", "NEUTRAL", app="mergify")
UPDATE = run("update / update armed PRs", "CANCELLED", workflow="pr-autoupdate.yml")
UNIT_OK = run("unit tests", "SUCCESS")
UNIT_RED = run("unit tests", "FAILURE")


def test_mergify_by_app_updater_by_workflow_a_ci_job_is_the_prs() -> None:
    assert (machinery(M_RULE), machinery(UPDATE), machinery(UNIT_OK)) == ("mergify", "pr-autoupdate", "")
    assert machinery(run("x", "FAILURE", workflow="pr-autoupdate-self.yml")) == "pr-autoupdate"


def test_machinery_by_name_only_when_no_app_is_known() -> None:
    assert machinery({"__typename": "CheckRun", "name": RULE}) == "mergify"
    assert machinery(run(RULE, "FAILURE", app=None)) == "mergify"
    assert machinery(run(RULE, "FAILURE")) == ""  # a lookalike-named CI job is the PR's
    assert machinery({"__typename": "CheckRun", "name": "unit"}) == ""


def test_a_status_context_is_never_machinery() -> None:
    assert machinery(status("Mergify Merge Queue", "FAILURE")) == ""


def test_an_app_with_no_workflow_run_is_the_prs() -> None:
    assert machinery({"__typename": "CheckRun", "name": "x", "checkSuite": {"app": {"slug": "other"}}}) == ""


def test_machinery_alone_never_fails_the_pr() -> None:
    incident = head(UNIT_OK, M_RULE, M_QUEUE, run("Summary", "SUCCESS", app="mergify"), UPDATE)
    assert failing_names(incident) == []


def test_beside_a_real_red_only_the_real_check_is_named() -> None:
    assert failing_names(head(UNIT_RED, M_RULE, M_QUEUE, UPDATE)) == ["unit tests"]


def test_failing_names_sorted_status_contexts_included() -> None:
    c = head(UNIT_RED, run("lint", "SUCCESS"), status("ci/x", "ERROR"), run("unit tests", "TIMED_OUT"))
    assert failing_names(c) == ["ci/x", "unit tests"]


def test_queued_and_waiting_shapes_are_not_red() -> None:
    queued = head(
        UNIT_OK,
        run("Mergify Merge Queue", None, app="mergify", status="IN_PROGRESS"),
        run(RULE, None, app="mergify", status="IN_PROGRESS"),
    )
    waiting = head(run("unit tests", None, status="IN_PROGRESS"), M_QUEUE)
    assert failing_names(queued) == failing_names(waiting) == []


@pytest.mark.parametrize(
    ("node", "state"),
    [
        (run("a", "SUCCESS"), "SUCCESS"),
        (run("a", "CANCELLED"), "CANCELLED"),
        (run("a", None), "PENDING"),  # completed with no conclusion
        (run("a", "FAILURE", status="IN_PROGRESS"), "PENDING"),
        (status("s", "expected"), "PENDING"),
        (status("s", "STALE"), "STALE"),  # GitHub's own word for anything else
        ({"__typename": "StatusContext"}, "PENDING"),
    ],
)
def test_states(node: dict[str, object], state: str) -> None:
    assert rows(head(node)) == [CheckRow(str(node.get("name") or node.get("context") or "?"), state, "")]


def test_a_truncated_or_absent_list_is_unreadable_never_green() -> None:
    assert rows(head(UNIT_OK, total=150)) is None
    assert rows({"statusCheckRollup": {"state": "FAILURE"}}) is None
    assert rows(None) is None
    assert rows(head("junk")) is None  # type: ignore[arg-type]
    assert failing_names(head(UNIT_RED, total=150)) == []


def test_rows_carry_the_machinery_label() -> None:
    assert rows(head(UNIT_RED, M_RULE)) == [
        CheckRow("unit tests", "FAILURE", ""),
        CheckRow(RULE, "FAILURE", "mergify"),
    ]


def test_a_custom_spec() -> None:
    spec = Machinery(
        apps={"Queue-Bot": "bot"}, workflows={"merge-train.yml": "train"}, names=((re.compile("q-.*"), "q"),)
    )
    assert spec.apps == {"queue-bot": "bot"}
    assert machinery(run("x", "FAILURE", app="queue-bot"), spec) == "bot"
    assert machinery(run("x", "FAILURE", workflow="merge-train.yml"), spec) == "train"
    assert machinery({"__typename": "CheckRun", "name": "q-1"}, spec) == "q"
    assert machinery(M_RULE, spec) == ""
    assert failing_names(head(run("x", "FAILURE", app="queue-bot"), UNIT_RED), spec) == ["unit tests"]


def test_the_spec_is_frozen() -> None:
    with pytest.raises(TypeError):
        checks.DEFAULT.apps["other"] = "x"  # type: ignore[index]


def test_machinery_is_hashable_and_equal_by_value() -> None:
    assert hash(checks.Machinery()) == hash(checks.DEFAULT)
    assert {checks.DEFAULT: 1}[checks.Machinery()] == 1
    assert checks.Machinery(apps={"Other": "o"}) == checks.Machinery(apps={"other": "o"})
    assert hash(checks.Machinery(apps={"x": "y"})) != hash(checks.DEFAULT)
