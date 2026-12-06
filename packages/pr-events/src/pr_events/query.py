"""The GraphQL reads: open pull requests, each with its head commit's checks.

`CHECK_FRAGMENT` is one `statusCheckRollup.contexts` node: a check run with the app and workflow
that posted it (what `checks.machinery` reads), or a commit-status context. Two reads carry the same
pull-request fields (`PR_FIELDS` + the head):

- `pr_query`: one repository's open pull requests. Variables `$o` (owner), `$n` (name), `$after`.
- `search_query`: every pull request a search matches, across repositories, in ONE read per page
  (`is:open is:pr user:<owner>` is every open PR in an owner's repositories). Variables `$q` (the
  search), `$after`. Each PR names its repository (`repository.nameWithOwner`).

GraphQL's rate-limit cost counts the connections a query asks for, not the nodes that come back:
a page of 50 PRs with 100 checks each costs about 2 points. Both reads ask for `rateLimit` so a
caller can measure it (`engine.Watch.rate`).

`updaters` adds one probe per workflow file whose presence on the default branch means something
merges the base into a repository's PR branches (`UPDATER_ALIAS` + its index): on the repository
node in `pr_query`, on each PR's `repository` in `search_query`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "CHECK_FRAGMENT",
    "PR_FIELDS",
    "PR_PAGE",
    "UPDATER_ALIAS",
    "Reader",
    "pr_query",
    "search_query",
]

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
#: The pull-request fields both reads carry, before the head commit: what `engine.events` and
#: `stale` read (the clock seeds from `createdAt` and the head's `committedDate`).
PR_FIELDS = (
    "number isDraft mergeable mergeStateStatus title headRefName createdAt author{login} "
    "autoMergeRequest{enabledAt} labels(first:20){nodes{name}} "
)
_HEAD = (
    "commits(last:1){nodes{commit{oid committedDate statusCheckRollup{state contexts(first:100){totalCount nodes{"
    + CHECK_FRAGMENT
    + "}}}}}}"  # contexts.nodes, contexts, rollup, commit, nodes, commits
)
_RATE = "rateLimit{cost remaining resetAt} "


class Reader(Protocol):
    """Runs a GraphQL query: `(data, "")`, or `(None, why)` in the reader's own words."""

    def __call__(self, query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
        """Run `query` with `variables` (`o` and `n`, or `q`; `after` past the first page)."""
        ...


_WORKFLOW = re.compile(r"[A-Za-z0-9._-]+\.ya?ml")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _probes(updaters: Sequence[str]) -> str:
    probes = []
    for i, name in enumerate(updaters):
        if not _WORKFLOW.fullmatch(name):
            raise ValueError(f"not a workflow file name: {name!r}")
        probes.append(f'{UPDATER_ALIAS}{i}:object(expression:"HEAD:.github/workflows/{name}"){{__typename}}')
    return "".join(probes)


def _page(page: int) -> str:
    if not 1 <= page <= 100:  # GitHub's connection bound
        raise ValueError(f"page must be 1-100: {page}")
    return str(page)


def _extra(extra: Sequence[str]) -> str:
    for name in extra:
        if not _FIELD.fullmatch(name):
            raise ValueError(f"not a plain field name: {name!r}")
    return "".join(f"{name} " for name in extra)


def pr_query(updaters: Sequence[str] = (), *, page: int = PR_PAGE, extra: Sequence[str] = ()) -> str:
    """One repository's open-PR query, with one probe per updater workflow file.

    Args:
        updaters: workflow file names under `.github/workflows/` (`pr-autoupdate.yml`).
        page: open PRs per page (1-100, GitHub's bound).
        extra: more scalar PullRequest fields to read (`body`), each a plain field name.

    Returns:
        The query text; its variables are `o`, `n` and the optional cursor `after`
        (`pullRequests.pageInfo.endCursor` of the page before).

    Raises:
        ValueError: a name that is not a plain workflow file name or field name (each is spliced into
            the query), or a page size outside 1-100.
    """
    prs = "pullRequests(states:OPEN,first:" + _page(page) + ",after:$after){totalCount "
    prs += "pageInfo{hasNextPage endCursor} nodes{" + PR_FIELDS + _extra(extra) + _HEAD + "}}"
    top = "query($o:String!,$n:String!,$after:String){" + _RATE + "repository(owner:$o,name:$n){"
    return top + _probes(updaters) + prs + "}}"


def search_query(updaters: Sequence[str] = (), *, page: int = PR_PAGE, extra: Sequence[str] = ()) -> str:
    """The cross-repository query: every pull request a search matches, one read per page.

    Args:
        updaters: workflow file names probed on each PR's repository.
        page: PRs per page (1-100, GitHub's bound).
        extra: more scalar PullRequest fields to read (`body`), each a plain field name.

    Returns:
        The query text; its variables are `q` (a search such as `is:open is:pr user:<owner>`) and
        the optional cursor `after` (`search.pageInfo.endCursor` of the page before). A node that
        is not a pull request comes back empty.

    Raises:
        ValueError: as `pr_query`.
    """
    repo = "repository{nameWithOwner " + _probes(updaters) + "} "
    pr = "... on PullRequest{" + PR_FIELDS + _extra(extra) + repo + _HEAD + "}"
    search = "search(query:$q,type:ISSUE,first:" + _page(page) + ",after:$after){issueCount "
    search += "pageInfo{hasNextPage endCursor} nodes{" + pr + "}}"
    return "query($q:String!,$after:String){" + _RATE + search + "}"
