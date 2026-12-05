"""ports -- what the research usecases are handed: the search provider, the rerank, the page
fetchers and the ledger. A consumer's composition root binds them to its adapters; tests bind fakes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

#: (query, documents, timeout_s) -> one relevance score per document, INPUT order. May raise.
Rerank = Callable[[str, list[str], float], list[float]]


@runtime_checkable
class SearchProvider(Protocol):
    def search(
        self, query: str, *, recency: str | None = None, category: str | None = None, engines: list[str] | None = None
    ) -> dict[str, Any]: ...

    def registry(self, now: float | None = None) -> tuple[frozenset[str], frozenset[str]] | None: ...


@runtime_checkable
class Ledger(Protocol):
    def write(
        self,
        kind: str,
        provider: str,
        *,
        caller: str | None = None,
        lane: str | None = None,
        query: str | None = None,
        url: str | None = None,
        n_results: int | None = None,
        engines: str | None = None,
        latency_ms: int | None = None,
        nbytes: int | None = None,
        cache_hit: bool = False,
        error: object = None,
    ) -> None: ...


@runtime_checkable
class PageCache(Protocol):
    def get(self, url: str) -> str | None: ...

    def put(self, url: str, body: str) -> object: ...


@runtime_checkable
class Renderer(Protocol):
    """The JS-rendering tier: cleaned markdown, or None to fall back."""

    def fetch(self, url: str) -> str | None: ...


@runtime_checkable
class PlainFetch(Protocol):
    """The direct tier: cleaned text; raises on refusal or failure."""

    def fetch_text(self, url: str) -> str: ...
