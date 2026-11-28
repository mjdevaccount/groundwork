from __future__ import annotations

import datetime as dt
from typing import Any

import httpx
import pytest

from market_ports import AllTiersFailed, Capability, FallbackChain, Hooks, RetryPolicy
from market_ports.chain import freshness
from market_ports.hooks import ResultEvent
from market_ports.testing import replay_client
from market_ports_tests.toy.adapter import TOY, TOY_BACKUP

GOOD = {"data": [{"sym": "AAA", "bid": 1.0, "ask": 1.1, "px": 1.05, "t": 1893596400}]}  # 15:00:00Z
QUERY = {"symbols": ["AAA"]}


def _tier(provider: Any, answer: Any, clock: Any, **kw: Any) -> Any:
    client, _ = replay_client({("GET", "/v0/quotes"): answer})
    creds = {"token": "x"} if provider.credential_names else {}
    return provider.bind(credentials=creds, client=client, clock=clock, retry=RetryPolicy(attempts=1), **kw)


async def test_primary_answers_with_tier_zero_and_freshness(clock: Any) -> None:
    events: list[ResultEvent] = []
    chain = FallbackChain(
        Capability.QUOTES,
        [_tier(TOY, GOOD, clock), _tier(TOY_BACKUP, GOOD, clock)],
        hooks=Hooks(on_result=events.append),
    )
    result = await chain.fetch(QUERY)
    assert (result.tier, result.provider, result.failures) == (0, "toy", ())
    assert result.freshness == dt.timedelta(seconds=5)
    assert events == [ResultEvent("quotes", "toy", 0, 1, dt.timedelta(seconds=5), ())]


@pytest.mark.parametrize(
    ("primary_answer", "reason"),
    [
        (httpx.Response(503), "vendor"),
        ({"data": [{"symbol": "AAA"}]}, "contract"),
        ({"data": []}, "empty"),
    ],
)
async def test_falls_through_and_names_the_answering_tier(clock: Any, primary_answer: Any, reason: str) -> None:
    chain = FallbackChain(Capability.QUOTES, [_tier(TOY, primary_answer, clock), _tier(TOY_BACKUP, GOOD, clock)])
    result = await chain.fetch(QUERY)
    assert (result.tier, result.provider) == (1, "toy_backup")
    assert [(f.tier, f.provider, f.reason) for f in result.failures] == [(0, "toy", reason)]
    assert all(r.source == "toy_backup" for r in result.rows)


async def test_a_bad_query_is_a_tier_failure(clock: Any) -> None:
    chain = FallbackChain(Capability.QUOTES, [_tier(TOY, GOOD, clock)])
    with pytest.raises(AllTiersFailed) as info:
        await chain.fetch({"symbols": []})
    assert info.value.failures[0].reason == "query"


async def test_empty_can_be_an_answer(clock: Any) -> None:
    chain = FallbackChain(Capability.QUOTES, [_tier(TOY, {"data": []}, clock)], empty_is_failure=False)
    result = await chain.fetch(QUERY)
    assert result.rows == () and result.freshness is None


async def test_every_tier_failing_raises_with_each_reason(clock: Any) -> None:
    chain = FallbackChain(
        Capability.QUOTES, [_tier(TOY, httpx.Response(500), clock), _tier(TOY_BACKUP, {"data": []}, clock)]
    )
    with pytest.raises(AllTiersFailed, match=r"\[0\] toy: vendor.*\[1\] toy_backup: empty") as info:
        await chain.fetch(QUERY)
    assert [f.reason for f in info.value.failures] == ["vendor", "empty"]


async def test_an_unexpected_error_propagates_unless_listed(clock: Any) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("adapter bug")

    with pytest.raises(RuntimeError, match="adapter bug"):
        await FallbackChain(Capability.QUOTES, [_tier(TOY, boom, clock)]).fetch(QUERY)
    chain = FallbackChain(
        Capability.QUOTES, [_tier(TOY, boom, clock), _tier(TOY_BACKUP, GOOD, clock)], retry_on=(RuntimeError,)
    )
    result = await chain.fetch(QUERY)
    assert result.tier == 1 and result.failures[0].reason == "error"
    assert "RuntimeError: adapter bug" in result.failures[0].detail


def test_construction_checks_tiers(clock: Any) -> None:
    with pytest.raises(ValueError, match="at least one tier"):
        FallbackChain(Capability.QUOTES, [])
    with pytest.raises(ValueError, match="does not serve option_chain"):
        FallbackChain(Capability.OPTION_CHAIN, [_tier(TOY, GOOD, clock)])


def test_freshness_is_none_without_event_times() -> None:
    assert freshness([]) is None


def test_freshness_reads_a_chain_snapshot_s_quotes() -> None:
    from decimal import Decimal

    from market_ports import ChainSnapshot, OptionQuote, OptionRight

    recv = dt.datetime(2030, 1, 2, 15, 0, 10, tzinfo=dt.UTC)
    q = OptionQuote(
        symbol="A300104C00010000",
        vendor_symbol="A300104C00010000",
        underlying="A",
        expiry=dt.date(2030, 1, 4),
        strike=Decimal("10"),
        right=OptionRight.CALL,
        ts_event=dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC),
        source="p",
        ts_recv=recv,
    )
    snap = ChainSnapshot(underlying="A", expiry=dt.date(2030, 1, 4), quotes=(q,), source="p", ts_recv=recv)
    assert freshness([snap]) == dt.timedelta(seconds=10)
