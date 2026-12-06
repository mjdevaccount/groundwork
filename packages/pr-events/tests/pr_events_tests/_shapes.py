"""The GraphQL shapes the tests feed: check nodes, head commits, pull requests and a scripted reader."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

RULE = "Rule: queue every ready PR (queue)"


def run(
    name: str,
    conclusion: str | None,
    *,
    app: str | None = "github-actions",
    workflow: str = "ci.yml",
    status: str = "COMPLETED",
) -> dict[str, Any]:
    """One check run; a `github-actions` run names its workflow file, another app names none."""
    suite: dict[str, Any] | None = None
    if app is not None:
        wf = {"workflow": {"resourcePath": f"/o/r/actions/workflows/{workflow}"}}
        suite = {"app": {"slug": app}, "workflowRun": wf if app == "github-actions" else None}
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "checkSuite": suite}


def status(context: str, state: str) -> dict[str, Any]:
    """One commit-status context."""
    return {"__typename": "StatusContext", "context": context, "state": state}


def head(
    *nodes: Mapping[str, Any], total: int | None = None, rollup: str = "FAILURE", oid: str = "a" * 40
) -> dict[str, Any]:
    """A head commit carrying these check nodes (`total` above their count = a truncated list)."""
    return {
        "oid": oid,
        "statusCheckRollup": {
            "state": rollup,
            "contexts": {"totalCount": len(nodes) if total is None else total, "nodes": list(nodes)},
        },
    }


def pr(
    num: int,
    sha: str,
    *,
    mss: str = "BLOCKED",
    mergeable: str = "MERGEABLE",
    fails: Sequence[str] = (),
    machinery: Sequence[str] = (),
    draft: bool = False,
    labels: Sequence[str] = (),
    total: int | None = None,
    rollup: str | None = None,
    checks: Sequence[Mapping[str, Any]] = (),
    created: str | None = None,
    committed: str | None = None,
    login: str = "someone",
    title: str = "",
    ref: str = "topic",
    slug: str | None = None,
) -> dict[str, Any]:
    """One open PR: its own failing checks (`fails`), Mergify's failing ones (`machinery`), any other
    check nodes (`checks`), its dates, author, title and head branch; `slug` names its repository
    (a search hit)."""
    nodes = [run(f, "FAILURE") for f in fails] + [run(m, "FAILURE", app="mergify") for m in machinery]
    nodes += [dict(c) for c in checks]
    commit = head(*nodes, total=total, rollup=rollup or ("FAILURE" if fails or machinery else "SUCCESS"), oid=sha * 5)
    if committed is not None:
        commit["committedDate"] = committed
    out: dict[str, Any] = {
        "number": num,
        "isDraft": draft,
        "mergeable": mergeable,
        "mergeStateStatus": mss,
        "title": title,
        "headRefName": ref,
        "author": {"login": login},
        "labels": {"nodes": [{"name": n} for n in labels]},
        "commits": {"nodes": [{"commit": commit}]},
    }
    if created is not None:
        out["createdAt"] = created
    if slug is not None:
        out["repository"] = {"nameWithOwner": slug}
    return out


def repo(*prs: Mapping[str, Any], total: int | None = None, after: str | None = None, **extra: Any) -> dict[str, Any]:
    """A `repository` node with these open PRs (`total` above their count = a truncated list).

    `after` is the page's end cursor: a page that names one has a next page.
    """
    prs_node: dict[str, Any] = {"totalCount": len(prs) if total is None else total, "nodes": list(prs)}
    if after is not None:
        prs_node["pageInfo"] = {"hasNextPage": True, "endCursor": after}
    return {"pullRequests": prs_node, **extra}


def search(*prs: Mapping[str, Any], total: int | None = None, after: str | None = None) -> dict[str, Any]:
    """A `search` node with these hits (`total` above their count = a truncated answer).

    `after` is the page's end cursor: a page that names one has a next page.
    """
    node: dict[str, Any] = {"issueCount": len(prs) if total is None else total, "nodes": list(prs)}
    if after is not None:
        node["pageInfo"] = {"hasNextPage": True, "endCursor": after}
    return node


class Script:
    """A reader that answers each repository's reads in order: a dict is a repository, a str a failure.

    A search read (variable `q`) is answered from the steps under `"search"`, a dict being the
    `search` node.
    """

    def __init__(self, steps: Mapping[str, Sequence[Mapping[str, Any] | str]]) -> None:
        self.steps = {k: list(v) for k, v in steps.items()}
        self.calls: list[dict[str, str]] = []

    def __call__(self, query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
        self.calls.append(dict(variables))
        field = "search" if "q" in variables else "repository"
        step = self.steps["search" if field == "search" else f"{variables['o']}/{variables['n']}"].pop(0)
        return (None, step) if isinstance(step, str) else ({field: step}, "")
