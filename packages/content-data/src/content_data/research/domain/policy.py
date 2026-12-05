"""policy -- which hosts a research fetch refuses, and which it trusts more.

Two judgements that both key off a hostname, kept together because they are read together and
drift together: what is unfetchable (paywalls, bot-blocks) and what is worth more (regulators,
exchanges, a company's own IR). Pure: no I/O.
"""

from __future__ import annotations

import re

# Domains that hard-paywall or bot-block automated fetches: trying them burns up
# to ~32s (crawl4ai timeout + urllib fallback) and always fails. Blocked fetches
# return instantly so the model picks another source; their search SNIPPETS still
# flow through (free signal, fine to cite).
PAYWALLED_DOMAINS = (
    "wsj.com",
    "bloomberg.com",
    "ft.com",
    "barrons.com",
    "economist.com",
    "seekingalpha.com",
    "nytimes.com",
    "washingtonpost.com",
    "theinformation.com",
)
# Domains that are fetch black holes for reasons OTHER than paywalls (2026-07-30
# telemetry audit): msn.com syndicated copies dominate bing results but crawl4ai
# gets <200 chars and urllib gets ~1.6 KB of nav shell - 849 of 861 recent
# urllib fallbacks were msn. reuters/thestreet bot-block every fetch (top-2
# hard-failing domains). Instant per-domain message steers the model to a
# fetchable source; snippets still flow.
# SOURCE AUTHORITY — a PRIOR on the rerank, not a filter.
#
# Measured from the ledger's own fetch history (688 fetches across the top 20 hosts):
#   PRIMARY   sec.gov 102 · finance.yahoo.com 133
#   AGGREGATOR insidermonkey 99 · fool.com 47 · 247wallst 44 · zacks 31   (~32% of reads)
# A third of what was actually READ was a site that rewrites what sec.gov published, while
# sec.gov was in the same result set. The reranker scores topical relevance, and a rewrite is by
# construction about the same topic as its source — so relevance alone cannot separate them.
#
# WHY A PRIOR AND NOT A BLOCKLIST: an aggregator is sometimes the only coverage of something,
# and the last thing this plane needs is another hole carved into a policy to hide a case it got
# wrong. The weights below are deliberately SMALL — they reorder near-ties and are swamped by a
# genuine relevance gap, which a test pins. Unknown hosts are 1.0: the default is neutral, never
# suspicious, so a new good source is not punished for being new.
SOURCE_AUTHORITY = {
    # regulators + primary filings — the document everyone else is describing
    "sec.gov": 1.25,
    "federalreserve.gov": 1.25,
    "bls.gov": 1.25,
    "treasury.gov": 1.25,
    "bea.gov": 1.25,
    "cftc.gov": 1.25,
    "occ.gov": 1.2,
    "fdic.gov": 1.2,
    "ecb.europa.eu": 1.2,
    # exchanges + the venues themselves
    "nasdaq.com": 1.1,
    "nyse.com": 1.1,
    "cboe.com": 1.15,
    "cmegroup.com": 1.15,
    # primary corporate disclosure (wires carry the issuer's own words)
    "globenewswire.com": 1.1,
    "prnewswire.com": 1.1,
    "businesswire.com": 1.1,
    "accesswire.com": 1.05,
    # aggregators and content farms: they rewrite the above. Mild, not damning.
    "insidermonkey.com": 0.85,
    "fool.com": 0.85,
    "247wallst.com": 0.85,
    "zacks.com": 0.9,
    "gurufocus.com": 0.9,
    "benzinga.com": 0.9,
    "investorplace.com": 0.85,
    "marketbeat.com": 0.85,
    "stocktwits.com": 0.8,
    "aol.com": 0.85,
}
AUTHORITY_DEFAULT = 1.0


# A company's own investor-relations host is PRIMARY for that company — it publishes the
# release everyone else summarises. An enumeration can never cover this (there is one per
# issuer), so it is a pattern. Found by looking at what live search actually returns:
# an issuer's own investor-relations host ranked 6th on its earnings query while the explicit list matched
# nothing at all, which is the honest verdict on enumerating hosts by hand.
# Anchored to exactly <prefix>.<company>.<tld>, plus an optional 2-letter ccTLD so
# investor.example.co.uk works. The first version used `[a-z.]+` for the tail, which let
# `investor.blog.example.com` through — a company blog is not its filings desk. Caught by the
# lookalike test, which is why that test exists.
_IR_HOST_RE = re.compile(r"^(investor|investors|ir)\.[^.]+\.[a-z]{2,}(\.[a-z]{2})?$")


def authority_weight(host: str | None) -> float:
    """Multiplier for `host`, matching parent domains so `www.` and regional prefixes work."""
    h = (host or "").lower()
    if not h:
        return AUTHORITY_DEFAULT
    for d, w in SOURCE_AUTHORITY.items():
        if h == d or h.endswith("." + d):
            return w
    if _IR_HOST_RE.match(h):
        return 1.15
    return AUTHORITY_DEFAULT


BLOCKED_FETCH_DOMAINS = {
    "msn.com": "msn.com serves syndicated copies that render empty for us - "
    "search for and fetch the ORIGINAL publisher's page instead",
    "reuters.com": "reuters.com bot-blocks automated fetches - use its search "
    "snippet or fetch coverage from a different outlet",
    "thestreet.com": "thestreet.com bot-blocks automated fetches - use its search snippet or a different source",
    # 2026-11-25, MEASURED, not guessed: the mirrored search_calls, kind=fetch, 14 days.
    # Each host below failed EVERY fetch it was sent, crawl4ai and urllib alike, with zero
    # successes: stockanalysis 77/77, stocktitan.net 53/53, stockinvest.us 37/37, businesswire
    # 12/12, money.usnews 8/8. crawl4ai names the block each time (Cloudflare JS challenge, an
    # HTTP 403), and a log-volume check read that as a line over budget. A site that refuses
    # automated readers is honoured here, never worked around: no stealth, no proxy.
    # NOT listed, on the same evidence: benzinga 7/22 failed, investing 23/35, invezz 11/27,
    # tipranks 6/19, gurufocus 5/7. Each succeeds often enough that a refusal would cost real
    # pages. The bar is "never succeeded" over a window with volume (n >= 8); re-measuring is
    # one GROUP BY url_host, provider over the same table.
    "stockanalysis.com": "stockanalysis.com serves a Cloudflare challenge to every automated "
    "fetch - use its search snippet or a different source",
    "stocktitan.net": "stocktitan bot-blocks automated fetches (HTTP 403) - use its search "
    "snippet or the issuer's own release",
    "stocktitan.com": "stocktitan bot-blocks automated fetches - use its search snippet or the issuer's own release",
    "stockinvest.us": "stockinvest.us serves a Cloudflare challenge to every automated "
    "fetch - use its search snippet or a different source",
    "businesswire.com": "businesswire.com bot-blocks automated fetches (HTTP 403) - fetch the "
    "same release from the issuer's IR site or another wire",
    "money.usnews.com": "money.usnews.com bot-blocks automated fetches (HTTP 403) - use its "
    "search snippet or a different source",
}


def fetch_refusal_rule(host: str | None) -> tuple[str, str] | None:
    """Which DECLARED rule refuses `host` -> (rule, domain), or None. Pure: the one place the
    paywall and bot-block tables are matched, so a refusal, its ledger lane and a search hit's
    flag cannot disagree about a host. Parent-domain match, so `www.` and regional subdomains
    are covered."""
    h = (host or "").lower()
    if not h:
        return None
    for d in PAYWALLED_DOMAINS:
        if h == d or h.endswith("." + d):
            return "paywalled", d
    for d in BLOCKED_FETCH_DOMAINS:
        if h == d or h.endswith("." + d):
            return "blocked_domain", d
    return None
