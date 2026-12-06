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
#: Open pull requests per page. 100 PRs x 100 checks drew HTTP 502 from GitHub on a busy repository
#: (measured 2026-12-06); `engine.Watch` follows the cursor, so a smaller page costs reads, not PRs.
PR_PAGE = 50
#: The response key of updater probe `i` is `f"{UPDATER_ALIAS}{i}"`.
UPDATER_ALIAS = "updater"


class Reader(Protocol):
    """Runs a GraphQL query: `(data, "")`, or `(None, why)` in the reader's own words."""

    def __call__(self, query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
        """Run `query` with `variables` (`o`, `n`, and `after` past the first page)."""
        ...


_WORKFLOW = re.compile(r"[A-Za-z0-9._-]+\.ya?ml")


def pr_query(updaters: Sequence[str] = (), *, page: int = PR_PAGE) -> str:
    """The open-PR query, with one probe per updater workflow file.

    Args:
        updaters: workflow file names under `.github/workflows/` (`pr-autoupdate.yml`).
        page: open PRs per page (1-100, GitHub's bound).

    Returns:
        The query text; its variables are `o`, `n` and the optional cursor `after`
        (`pullRequests.pageInfo.endCursor` of the page before).

    Raises:
        ValueError: a name that is not a plain workflow file name (it is spliced into the query),
            or a page size outside 1-100.
    """
    if not 1 <= page <= 100:  # GitHub's connection bound
        raise ValueError(f"page must be 1-100: {page}")
    probes = []
    for i, name in enumerate(updaters):
        if not _WORKFLOW.fullmatch(name):
            raise ValueError(f"not a workflow file name: {name!r}")
        probes.append(f'{UPDATER_ALIAS}{i}:object(expression:"HEAD:.github/workflows/{name}"){{__typename}}')
    head = "commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:100){totalCount nodes{"
    head += CHECK_FRAGMENT + "}}}}}}"  # contexts.nodes, contexts, rollup, commit, nodes, commits
    prs = "pullRequests(states:OPEN,first:" + str(page) + ",after:$after){totalCount "
    prs += "pageInfo{hasNextPage endCursor} nodes{number isDraft mergeable "
    prs += "mergeStateStatus labels(first:20){nodes{name}} " + head + "}}"
    top = "query($o:String!,$n:String!,$after:String){repository(owner:$o,name:$n){"
    return top + "".join(probes) + prs + "}}"
