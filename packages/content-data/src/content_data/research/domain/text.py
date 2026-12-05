"""text -- the research stores' pure keys: the fetch-cache URL key, the FTS5 MATCH builder, 8-K labels.

No I/O: the repositories key their rows with these, and the tests pin each one's measured failure.
"""

from __future__ import annotations

import re
import urllib.parse
from email.utils import parsedate_to_datetime

# Params that identify a CLICK, not a document. Stripping them makes the same article fetched
# from a search result, a newsletter link and a share link collapse to one cache key.
_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "yclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "referrer",
        "source",
        "cmpid",
        "ncid",
        "sref",
        "spm",
        "scid",
        "__twitter_impression",
        "_hsenc",
        "_hsmi",
        "vero_id",
        "s_kwcid",
        "ito",
    }
)

#: Tokens an FTS5 MATCH expression carries at most.
FTS_MAX_TOKENS = 14


def canonical_url(u: str) -> str:
    """Fetch-cache key: the same DOCUMENT should produce the same string.

    Lowercases scheme+host, drops the fragment (never sent to a server anyway), sorts the
    surviving query params, and removes the tracking params above. NOT a general URL
    normaliser -- it deliberately does NOT touch the path (trailing slashes and case can be
    load-bearing on some servers), so a wrong guess here costs a cache miss, never a wrong page.
    """
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return u
    q = [
        (k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if k.lower() not in _TRACKING_PARAMS
    ]
    return urllib.parse.urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), p.path, urllib.parse.urlencode(sorted(q), doseq=True), "")
    )


def query_terms(text: str | None) -> list[str]:
    """The search terms of `text`, deduped case-insensitively, SHORT TICKERS FIRST -- the one
    tokenizer behind the FTS expression and the evidence/rerank prefilters.

    Short-ticker fix (2026-07-30): a {3,} floor silently dropped 1-2 char tickers (GM, F, GE, MU...)
    from every query on a TRADING box. The negative lookarounds reject letters that are part of a
    dotted abbreviation, so "U.S." no longer donates junk "U"/"S" tokens. Short tokens go first: with
    a cap applied afterwards, any question with >=14 long words dropped every ticker it was supposed
    to preserve ("...for F and GM heading into earnings" kept 14 stopwords and zero tickers)."""
    text = text or ""
    long_toks = [t for t in re.findall(r"[A-Za-z0-9$%.]{3,}", text) if not t.isdigit()]
    short_toks = re.findall(r"(?<![.\w&])([A-Z]{1,2})(?![.\w&])", text)
    seen: set[str] = set()
    out: list[str] = []
    for t in short_toks + long_toks:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def fts_query(text: str | None) -> str:
    """An FTS5 MATCH expression. Tokens are emitted double-quoted, so FTS5 reads them as literal
    phrases and a ticker named "OR" cannot inject an operator (verified)."""
    return " OR ".join('"{}"'.format(t.replace('"', "")) for t in query_terms(text)[:FTS_MAX_TOKENS])


def _present(term: str, text: str, low: str) -> bool:
    if len(term) > 2:
        return term.lower() in low
    # A 1-2 char ticker matches as a WORD, case-sensitively: "F" must not hit every "f".
    return re.search(rf"(?<![.\w&]){re.escape(term)}(?![.\w&])", text) is not None


def lexical_overlap(query: str | None, text: str | None) -> float:
    """Fraction of `query_terms(query)` present in `text`, 0..1 -- the lexical prefilter and the
    fallback ORDER when the reranker is down (cheap, deterministic, a different scale)."""
    terms = query_terms(query)
    if not terms:
        return 0.0
    body = text or ""
    low = body.lower()
    return round(sum(1 for t in terms if _present(t, body, low)) / len(terms), 4)


def top_by_overlap(query: str | None, chunks: list[str], cap: int) -> list[int]:
    """Indices of the `cap` chunks with the most query-term overlap (ties to the earlier chunk),
    in document order -- the one lexical prefilter the fetch and evidence paths share."""
    ranked = sorted(range(len(chunks)), key=lambda i: (-lexical_overlap(query, chunks[i]), i))
    return sorted(ranked[:cap])


# 8-K item codes -> what they mean (2026-07-30). Bare "8-K items: 5.02, 9.01" is uninterpretable to
# a 9B, and the code IS the signal on a filings feed ("5.02 Departure of Directors" vs "2.02 Results
# of Operations" are different trades); 23% of rows are item-code-line only.
ITEM_LABELS = {
    "1.01": "Entry into a Material Definitive Agreement",
    "1.02": "Termination of a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership",
    "1.05": "Material Cybersecurity Incident",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.03": "Creation of a Direct Financial Obligation",
    "2.04": "Triggering Events That Accelerate a Financial Obligation",
    "2.05": "Costs Associated with Exit or Disposal Activities",
    "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Listing Rule",
    "3.02": "Unregistered Sales of Equity Securities",
    "3.03": "Material Modification to Rights of Security Holders",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements",
    "5.01": "Changes in Control of Registrant",
    "5.02": "Departure/Election of Directors or Principal Officers",
    "5.03": "Amendments to Articles or Bylaws; Change in Fiscal Year",
    "5.07": "Submission of Matters to a Vote of Security Holders",
    "5.08": "Shareholder Director Nominations",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Events",
    "9.01": "Financial Statements and Exhibits",
}


def item_codes_line(codes: list[object]) -> str:
    """`8-K items: 5.02 (Departure/...), 9.99` for the first six codes; '' for none."""
    if not codes:
        return ""
    return "8-K items: {}\n".format(
        ", ".join((f"{c} ({ITEM_LABELS[str(c)]})") if str(c) in ITEM_LABELS else str(c) for c in codes[:6])
    )


def signal_day(published_at: str | None, fetched_at: str | None) -> str:
    """Best-effort YYYY-MM-DD: published_at is RFC822 for yahoo, ISO for edgar."""
    try:
        if published_at:
            if "," in published_at or published_at[:3].isalpha():
                return parsedate_to_datetime(published_at).strftime("%Y-%m-%d")
            return published_at[:10]
    except Exception:  # null-ok: an unparseable stamp falls back to the fetch day, as before
        pass
    return (fetched_at or "")[:10]
