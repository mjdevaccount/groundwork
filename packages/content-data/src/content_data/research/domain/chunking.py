"""chunking -- a fetched page cut into rerankable chunks, and the budgeted pick back out. PURE.

Instead of returning a blind prefix, a fetch splits the page into chunks, reranks them against the
query, and returns the most relevant chunks in ORIGINAL document order within a budget -- so a fact
deep in a long filing is found instead of truncated away. Table rows are kept intact with their
header. The rerank itself is the caller's (injected); this module only cuts and picks.
"""

from __future__ import annotations

import re

from content_data.research.domain.text import top_by_overlap

FETCH_HARD_CAP = 200_000  # max page chars to read before chunking
FETCH_WHOLE_UNDER = 8_000  # pages this small are returned whole (skip rerank)
FETCH_BUDGET = 7_000  # chars of reranked page content returned per fetch
CHUNK_SIZE = 1400  # ~350 tok; stays inside the reranker's 512-tok window
CHUNK_SEPS = ["\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", ""]
TABLE_ROWS = 8  # markdown-table rows per chunk (header re-prepended)
MAX_RERANK_CHUNKS = 60  # bound reranker CPU cost on huge pages
_TABLE_RE = re.compile(r"(?m)^\|.*\n\|[ :\-|]+\|.*(?:\n\|.*)*")


def clean_page(text: str | None) -> str:
    """Normalize newlines and trim, but PRESERVE line/paragraph breaks (a whitespace collapse
    flattened every newline, destroying table rows before chunking could see them)."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _pack(pieces: list[str], joiner: str, size: int) -> list[str]:
    """Greedily merge small pieces up to `size`, rejoining with `joiner`."""
    out: list[str] = []
    buf: list[str] = []
    cur = 0
    for p in pieces:
        add = len(p) + (len(joiner) if buf else 0)
        if buf and cur + add > size:
            out.append(joiner.join(buf))
            buf, cur = [], 0
            add = len(p)
        buf.append(p)
        cur += add
    if buf:
        out.append(joiner.join(buf))
    return out


def _recursive_split(text: str, seps: list[str], size: int) -> list[str]:
    """Split on the coarsest present separator, recurse finer into any piece still over `size`,
    merge small pieces back up."""
    sep, rest = "", []
    for i, s in enumerate(seps):
        if s == "" or s in text:
            sep, rest = s, seps[i + 1 :]
            break
    pieces = list(text) if sep == "" else text.split(sep)
    out: list[str] = []
    small: list[str] = []
    for p in pieces:
        if len(p) <= size:
            small.append(p)
            continue
        if small:
            out += _pack(small, sep, size)
            small = []
        out += _recursive_split(p, rest, size) if rest else [p]
    if small:
        out += _pack(small, sep, size)
    return [c for c in (x.strip() for x in out) if c]


def _chunk_table(tbl: str) -> list[str]:
    """Row-chunk a markdown table, re-prepending the header (name + separator rows) to every
    chunk so a bare number keeps its column label."""
    lines = [ln for ln in tbl.split("\n") if ln.strip()]
    if len(lines) <= 3 or len(tbl) <= CHUNK_SIZE:
        return [tbl.strip()]
    header, rows = lines[:2], lines[2:]
    return ["\n".join(header + rows[i : i + TABLE_ROWS]) for i in range(0, len(rows), TABLE_ROWS)]


def chunk_page(text: str) -> list[str]:
    """Carve markdown tables out (chunk them by row), recursively split the rest."""
    text = clean_page(text)
    chunks: list[str] = []
    pos = 0
    for m in _TABLE_RE.finditer(text):
        if m.start() > pos:
            chunks += _recursive_split(text[pos : m.start()], CHUNK_SEPS, CHUNK_SIZE)
        chunks += _chunk_table(m.group())
        pos = m.end()
    if pos < len(text):
        chunks += _recursive_split(text[pos:], CHUNK_SEPS, CHUNK_SIZE)
    return [c for c in chunks if c.strip()]


def rerank_candidates(query: str | None, chunks: list[str]) -> list[str]:
    """At most MAX_RERANK_CHUNKS chunks from ANYWHERE in the page, in document order.

    SELECT, don't truncate (2026-07-30): a hard prefix cut left 652 of 712 chunks (91.6%) of a real
    CNBC page structurally unreachable. A pure stride was tried and REJECTED (a needle falls
    between samples). So: a cheap lexical prefilter picks the most promising chunks anywhere,
    topped up with an even stride so a page with no lexical overlap still gets spread coverage."""
    if len(chunks) <= MAX_RERANK_CHUNKS:
        return chunks
    keep = set(top_by_overlap(query, chunks, MAX_RERANK_CHUNKS))
    step = max(1, len(chunks) // max(1, MAX_RERANK_CHUNKS // 3))
    for i in range(0, len(chunks), step):
        if len(keep) >= MAX_RERANK_CHUNKS:
            break
        keep.add(i)
    return [chunks[i] for i in sorted(keep)]


def pick_within_budget(cand: list[str], scores: list[float], budget: int) -> str:
    """The best-scored candidates that fit `budget`, joined in ORIGINAL document order. Rank and
    take, no absolute cutoff: correct under a 0-1 reranker and a raw-logit one alike."""
    picked: list[int] = []
    used = 0
    for i in sorted(range(len(cand)), key=lambda j: -scores[j]):
        if picked and used + len(cand[i]) + 5 > budget:
            continue
        picked.append(i)
        used += len(cand[i]) + 5
        if used >= budget:
            break
    return "\n...\n".join(cand[i] for i in sorted(picked))


def page_title(text: str) -> str:
    """The first markdown H1, whitespace-collapsed, or ''."""
    mt = re.search(r"(?im)^#\s+(.+)$", text)
    return re.sub(r"\s+", " ", mt.group(1)).strip()[:200] if mt else ""
