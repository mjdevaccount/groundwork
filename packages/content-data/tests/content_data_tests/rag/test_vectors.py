"""to_pgvector: the pgvector text literal, and its dimension refusal."""

from __future__ import annotations

import pytest

from content_data.rag.vectors import to_pgvector


def test_the_literal_keeps_float32_precision() -> None:
    assert to_pgvector([0.1, -2.0, 0.0]) == "[0.10000000,-2.00000000,0.00000000]"


def test_a_wrong_size_vector_is_refused_not_truncated() -> None:
    assert to_pgvector([1.0, 2.0], dim=2) == "[1.00000000,2.00000000]"
    with pytest.raises(ValueError, match="must be 3-dim, got 2"):
        to_pgvector([1.0, 2.0], dim=3)
