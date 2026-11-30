"""corpus -- a pack's retrieval corpus inside the shared rag store, declared as data (content 1.11).

One rag store (documents, chunks, vectors) holds every corpus the host indexes; each row carries a
`source` tag. Before this kind, the host knew which tags were whose by a constant in the pack's
search module, so a second pack had no way to say "these documents are mine" and a search scoped
to one pack was a tuple someone remembered to pass.

A pack contributes each corpus as kind `content_rag_corpus`:

    RagCorpus(name, sources, label, space=None)
        name     the contribution's key (`provides.content_rag_corpus`), a slug
        sources  the store `source` tags the corpus owns, one or more: a search scoped to the
                 corpus reads exactly these, and no other corpus may claim one of them
        label    display only: what a hit's provenance says it came from
        space    the embedding space the corpus is served from (the embedder stamp the vector leg
                 reads), or None for the store's own; a corpus re-embedded into a new space moves
                 by changing this one field

`check` holds each contribution to `corpus_errors` and its key's name, then the set of them to
`corpus_errors_across`: one source tag claimed by two corpora is a refusal at boot, so a search
scoped to one corpus can never answer from another's documents, whichever packs they come from.

What this kind does NOT carry yet, on purpose (each enters as a defaulted field appended in the
minor whose adoption step first uses it): the document walk that feeds the store, and the
per-source chunk header the embedder reads (changing that re-embeds the corpus, so it is its own
step). Scoring, ranking and the store itself are the host's, the same for every corpus.

Pure: no SQL, no clock, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

__all__ = ["RAG_CORPUS", "RagCorpus", "corpus_errors", "corpus_errors_across", "owner_of_source", "sources_of"]

#: the contribution kind
RAG_CORPUS = "content_rag_corpus"

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,59}$")
_SOURCE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


@dataclass(frozen=True)
class RagCorpus:
    """One corpus a pack declares (see the module docstring)."""

    name: str
    sources: tuple[str, ...]
    label: str
    space: str | None = None
    kind: str = RAG_CORPUS


def corpus_errors(c: RagCorpus) -> list[str]:
    """Every way `c` breaks the kind on its own; empty when it holds."""
    errors: list[str] = []
    if not (isinstance(c.name, str) and _NAME.match(c.name)):
        errors.append(f"name {c.name!r} is not a slug")
    if not isinstance(c.sources, tuple) or not c.sources:
        errors.append("declares no sources (a tuple of the store's source tags it owns)")
    else:
        bad = [s for s in c.sources if not (isinstance(s, str) and _SOURCE.match(s))]
        if bad:
            errors.append(f"sources {bad!r} are not source tags ([a-z][a-z0-9_]*)")
        if len(set(c.sources)) != len(c.sources):
            errors.append("declares a source tag twice")
    if not (isinstance(c.label, str) and c.label.strip()):
        errors.append("has no label (what a hit's provenance says it came from)")
    if c.space is not None and not (isinstance(c.space, str) and c.space.strip()):
        errors.append(f"space {c.space!r} is neither None nor an embedder stamp")
    return errors


def corpus_errors_across(corpora: Iterable[RagCorpus]) -> list[str]:
    """The set of corpora held together: empty when no source tag is claimed by two of them."""
    claimed: dict[str, str] = {}
    errors: list[str] = []
    for c in sorted(corpora, key=lambda c: c.name):
        for s in c.sources:
            other = claimed.setdefault(s, c.name)
            if other != c.name:
                errors.append(f"corpora {other!r} and {c.name!r} both claim source {s!r}")
    return errors


def _items(corpora: Mapping[str, object] | Iterable[RagCorpus]) -> list[RagCorpus]:
    items = corpora.values() if isinstance(corpora, Mapping) else corpora
    return [c for c in items if isinstance(c, RagCorpus)]


def sources_of(corpora: Mapping[str, object] | Iterable[RagCorpus], *names: str) -> tuple[str, ...]:
    """The source tags a search scoped to `names` reads, in declaration order (every corpus when
    `names` is empty). A name no corpus carries raises KeyError: a scope that silently reads
    nothing is a search that answers 'no hits' for the wrong reason."""
    held = {c.name: c for c in _items(corpora)}
    missing = sorted(set(names) - set(held))
    if missing:
        raise KeyError(f"no rag corpus named {missing} (declared: {sorted(held)})")
    picked = [held[n] for n in names] if names else list(held.values())
    return tuple(s for c in picked for s in c.sources)


def owner_of_source(corpora: Mapping[str, object] | Iterable[RagCorpus], source: str) -> RagCorpus | None:
    """The corpus that owns a store source tag, or None. Unique once `corpus_errors_across` holds."""
    for c in _items(corpora):
        if source in c.sources:
            return c
    return None
