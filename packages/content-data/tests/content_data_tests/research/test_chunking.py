"""domain/chunking: a page cut into rerankable chunks and picked back within a budget."""

from __future__ import annotations

from content_data.research.domain import chunking as ch


def test_clean_page_keeps_paragraph_breaks_and_collapses_runs():
    assert ch.clean_page("a  \r\nb\n\n\n\nc ") == "a\nb\n\nc"
    assert ch.clean_page(None) == ""


def test_chunks_respect_the_size_and_lose_no_text():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 120 for i in range(12))
    chunks = ch.chunk_page(text)
    assert len(chunks) > 1
    assert all(len(c) <= ch.CHUNK_SIZE for c in chunks)
    assert "".join(chunks).replace(" ", "").replace("\n", "") == text.replace(" ", "").replace("\n", "")


def test_a_long_table_is_row_chunked_with_its_header_on_every_chunk():
    header = "| ticker | revenue |\n|---|---|"
    rows = "\n".join(f"| T{i} | {i * 1000} " + "x" * 150 + " |" for i in range(30))
    chunks = ch.chunk_page(f"intro text\n\n{header}\n{rows}\n\noutro text")
    table_chunks = [c for c in chunks if c.startswith("| ticker")]
    assert len(table_chunks) == 4  # 30 rows / TABLE_ROWS 8
    assert all(c.split("\n")[1] == "|---|---|" for c in table_chunks)


def test_rerank_candidates_reach_past_the_page_head():
    """The defect this replaced: a prefix cut left 91.6% of a long page unreachable."""
    chunks = [f"filler chunk {i}" for i in range(400)]
    chunks[350] = "ACME data center revenue 35.1B"
    cand = ch.rerank_candidates("ACME data center revenue", chunks)
    assert len(cand) == ch.MAX_RERANK_CHUNKS
    assert "ACME data center revenue 35.1B" in cand
    assert cand == [c for c in chunks if c in set(cand)], "document order is kept"


def test_small_pages_pass_through_whole():
    assert ch.rerank_candidates("q", ["a", "b"]) == ["a", "b"]


def test_pick_within_budget_takes_the_best_and_restores_document_order():
    cand = ["first " * 10, "second " * 10, "third " * 10]
    out = ch.pick_within_budget(cand, [0.1, 0.9, 0.8], budget=150)
    assert out == cand[1] + "\n...\n" + cand[2]
    # raw logits (negative) rank the same way: no absolute cutoff
    assert ch.pick_within_budget(cand, [-9.0, -1.0, -3.0], budget=80) == cand[1]


def test_page_title_is_the_first_h1():
    assert ch.page_title("intro\n#  Big   Title \n# second") == "Big Title"
    assert ch.page_title("no heading") == ""


def test_fetch_budgets_are_ordered():
    """A whole page under FETCH_WHOLE_UNDER skips the rerank; the budget returned is smaller still,
    and the hard cap bounds the work before chunking."""
    assert ch.FETCH_BUDGET < ch.FETCH_WHOLE_UNDER < ch.FETCH_HARD_CAP
