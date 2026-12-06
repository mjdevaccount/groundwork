"""The GraphQL read: a repository's open pull requests, each with its head commit's checks.

`CHECK_FRAGMENT` is one `statusCheckRollup.contexts` node: a check run with the app and workflow
that posted it (what `checks.machinery` reads), or a commit-status context. `pr_query` is the lean
read the watch runs every interval: no bodies, comments or files. Its variables are `$o` (owner) and
`$n` (name); `updaters` adds one probe per workflow file whose presence on the default branch means
something merges the base into this repository's PR branches (`UPDATER_ALIAS` + its index).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["CHECK_FRAGMENT", "PR_PAGE", "UPDATER_ALIAS", "Reader", "pr_query"]

#: One check node: what `checks.rows` and `checks.machinery` read.
CHECK_FRAGMENT = (
    "__typename ... on CheckRun{name status conclusion completedAt detailsUrl checkSuite{app{slug} "
    "workflowRun{workflow{resourcePath}}}} ... on StatusContext{context state createdAt}"
)
#: Open pull requests per read. More than this is a truncated read (`engine.Watch` says so).
PR_PAGE = 100
#: The response key of updater probe `i` is `f"{UPDATER_ALIAS}{i}"`.
UPDATER_ALIAS = "updater"


class Reader(Protocol):
    """Runs a GraphQL query: `(data, "")`, or `(None, why)` in the reader's own words."""

    def __call__(self, query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
        """Run `query` with `variables` (`o`, `n`)."""
        ...


_WORKFLOW = re.compile(r"[A-Za-z0-9._-]+\.ya?ml")


def pr_query(updaters: Sequence[str] = ()) -> str:
    """The open-PR query, with one probe per updater workflow file.

    Args:
        updaters: workflow file names under `.github/workflows/` (`pr-autoupdate.yml`).

    Returns:
        The query text; its variables are `o` and `n`.

    Raises:
        ValueError: a name that is not a plain workflow file name (it is spliced into the query).
    """
    probes = []
    for i, name in enumerate(updaters):
        if not _WORKFLOW.fullmatch(name):
            raise ValueError(f"not a workflow file name: {name!r}")
        probes.append(f'{UPDATER_ALIAS}{i}:object(expression:"HEAD:.github/workflows/{name}"){{__typename}}')
    head = "commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:100){totalCount nodes{"
    head += CHECK_FRAGMENT + "}}}}}}"  # contexts.nodes, contexts, rollup, commit, nodes, commits
    prs = "pullRequests(states:OPEN,first:" + str(PR_PAGE) + "){totalCount nodes{number isDraft mergeable "
    prs += "mergeStateStatus labels(first:20){nodes{name}} " + head + "}}"
    return "query($o:String!,$n:String!){repository(owner:$o,name:$n){" + "".join(probes) + prs + "}}"
