"""Source authority (a rerank PRIOR, never a filter) and the fetch-refusal matcher. Measured
motivation: ~32% of what was fetched was an aggregator rewriting a primary source that was in the
same result set."""

from __future__ import annotations

import pytest

from content_data.research.domain.policy import (
    BLOCKED_FETCH_DOMAINS,
    PAYWALLED_DOMAINS,
    SOURCE_AUTHORITY,
    authority_weight,
    fetch_refusal_rule,
)


def test_parent_domain_matching():
    assert authority_weight("www.sec.gov") == SOURCE_AUTHORITY["sec.gov"]
    assert authority_weight("investor.sec.gov") == SOURCE_AUTHORITY["sec.gov"]


@pytest.mark.parametrize("host", ["some-new-research-shop.example", "", None])
def test_unknown_hosts_are_neutral_not_suspicious(host):
    """A new good source is not punished for being new: the prior speaks only about hosts
    someone deliberately classified."""
    assert authority_weight(host) == 1.0


def test_primary_outranks_aggregator_on_a_near_tie_but_not_a_clear_gap():
    """A rewrite is as 'about' the topic as its source, so relevance alone cannot separate
    them; yet a genuine relevance gap must swamp the prior, or it is a blocklist wearing one."""
    assert 0.80 * authority_weight("www.sec.gov") > 0.82 * authority_weight("www.insidermonkey.com")
    assert 0.95 * authority_weight("www.fool.com") > 0.30 * authority_weight("www.sec.gov")


def test_weights_stay_within_a_sane_band():
    for host, w in SOURCE_AUTHORITY.items():
        assert 0.75 <= w <= 1.30, f"{host} weight {w} is outside the prior band"


@pytest.mark.parametrize("host", ["investor.nvidia.com", "investors.apple.com", "ir.tesla.com"])
def test_company_ir_hosts_are_primary_by_pattern(host):
    assert authority_weight(host) > 1.0


@pytest.mark.parametrize("host", ["www.investing.com", "investor.blog.example.com"])
def test_the_ir_pattern_does_not_swallow_lookalikes(host):
    assert authority_weight(host) == 1.0


def test_fetch_refusal_rule_names_the_declared_rule():
    """One matcher drives the refusal, its ledger lane and a hit's fetchable flag."""
    for d in PAYWALLED_DOMAINS:
        assert fetch_refusal_rule("www." + d) == ("paywalled", d)
    for d in BLOCKED_FETCH_DOMAINS:
        assert fetch_refusal_rule("www." + d) == ("blocked_domain", d)
    assert fetch_refusal_rule("notstockanalysis.com") is None  # suffix, not substring
    assert fetch_refusal_rule("") is None
    assert fetch_refusal_rule(None) is None
