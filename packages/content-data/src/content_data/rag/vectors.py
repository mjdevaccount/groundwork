"""Vectors in and out of the rag store: the embed result's vectors, and pgvector's text literal.

A rag store writes vectors and its store step embeds them, and the core imports no adapter, so
the three pieces every embedder caller shares live here:

  Embedder     the port: llm-ports' `Embedder` Protocol, the one the host's adapter implements
  vectors()    an ok embed result as lists, `EmbedError` on any other outcome
  to_pgvector  pgvector's input literal. The
               `pgvector` package (which has `Vector.to_text`) is not a dependency and its literal
               carries no dimension check, so this stays.
"""

from __future__ import annotations

from llm_ports.ports import Embedded, Embedder


class EmbedError(Exception):
    """An embed call came back with any outcome but ok (gated / unavailable / invalid / ...)."""


def vectors(res: Embedded) -> list[list[float]]:
    """The vectors of an ok call, as lists (pgvector / numpy input); `EmbedError` otherwise."""
    if not res.ok:
        raise EmbedError(f"embeddings {res.outcome}: {res.reason}")
    return [list(v) for v in res.vectors]


def to_pgvector(vec: list[float], *, dim: int | None = None) -> str:
    """Float list -> pgvector input literal '[0.1,...]'. `dim` refuses a wrong-size vector rather
    than storing a truncated one -- a 512-dim vector in a 1024 column would either error later or,
    worse, cosine against garbage. 8 decimals keep a float32 exactly (pgvector stores float4)."""
    if dim is not None and len(vec) != dim:
        raise ValueError(f"embedding must be {dim}-dim, got {len(vec)}")
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


__all__ = ["EmbedError", "Embedder", "to_pgvector", "vectors"]
