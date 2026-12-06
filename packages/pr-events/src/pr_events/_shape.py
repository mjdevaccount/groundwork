"""Safe readers over a GraphQL answer: a missing or mistyped field reads as empty, never as an error."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def dict_(v: object) -> Mapping[str, Any]:
    """`v` when it is a mapping, else an empty one."""
    return v if isinstance(v, Mapping) else {}


def nodes(v: object) -> list[Mapping[str, Any]]:
    """The mapping entries of `v.nodes`, or `[]`."""
    got = dict_(v).get("nodes")
    return [n for n in got if isinstance(n, Mapping)] if isinstance(got, list) else []


def head(pr: Mapping[str, Any]) -> Mapping[str, Any]:
    """The PR's head commit node (`commits(last:1)`), or an empty mapping."""
    heads = nodes(pr.get("commits"))
    return dict_(heads[0].get("commit")) if heads else {}
