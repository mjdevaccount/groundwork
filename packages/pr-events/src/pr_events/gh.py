"""The one thin reader: a GraphQL query through the `gh` CLI (`gh api graphql`), never retried here.

It answers `query.Reader`'s contract: `(data, "")` when the response names a repository or a search
and carries no error, else `(None, why)` with gh's or GraphQL's own words: a partial answer (`data` beside
`errors`) is a failed read (auth, rate limit, not found, a timeout, gh missing). A caller that
wants retries or a budget injects its own reader instead; this one is the floor.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pr_events.query import Reader

__all__ = ["TIMEOUT_S", "graphql", "reader"]

#: One read's bound. A read that takes longer is `(None, "gh timed out ...")`: BLIND, never a hang.
TIMEOUT_S = 60.0
_WHY_CHARS = 160


def _why(text: str) -> str:
    return " ".join(text.split())[:_WHY_CHARS]


def reader(*, gh: str = "gh", timeout: float = TIMEOUT_S) -> Reader:
    """A reader bound to a gh executable and a timeout.

    Args:
        gh: the gh executable.
        timeout: seconds before a read is abandoned.

    Returns:
        `graphql` with those two fixed.
    """

    def read(query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
        return _run(gh, timeout, query, variables)

    return read


def graphql(query: str, /, **variables: str) -> tuple[Mapping[str, Any] | None, str]:
    """Run `query` through `gh api graphql`, each variable passed as a raw string (`-f`).

    Args:
        query: the GraphQL text.
        **variables: the query's string variables.

    Returns:
        `(data, "")` when `data.repository` or `data.search` is present, else `(None, why)`.
    """
    return _run("gh", TIMEOUT_S, query, variables)


def _run(gh: str, timeout: float, query: str, variables: Mapping[str, str]) -> tuple[Mapping[str, Any] | None, str]:
    argv = [gh, "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        argv += ["-f", f"{key}={value}"]
    try:
        done = subprocess.run(  # an argv, never a shell
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
        )
    except FileNotFoundError:
        return None, f"{gh} not found"
    except subprocess.TimeoutExpired:
        return None, f"gh timed out after {timeout:g}s"
    try:
        body = json.loads(done.stdout)
    except ValueError:
        body = None
    body = body if isinstance(body, Mapping) else {}
    # A PARTIAL answer is a failed read: GraphQL returns `data` beside `errors` (gh exits 1), and the
    # field an error nulled -- a PR's statusCheckRollup -- would read as "no checks", never red.
    errors = body.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        return None, _why(str(first.get("message") or first) if isinstance(first, Mapping) else str(first))
    if done.returncode != 0:
        return None, _why(done.stderr or done.stdout or f"gh exited {done.returncode}")
    data = body.get("data")
    if isinstance(data, Mapping) and any(isinstance(data.get(k), Mapping) for k in ("repository", "search")):
        return data, ""
    return None, "no repository or search in the response"
