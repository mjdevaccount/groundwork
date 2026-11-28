"""Spec (a) chain semantics: one query for every tier, per-symbol fallback, basis check, verdicts."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import BaseModel, ValidationError

import primitives_kit
from market_ports import (
    DAILY,
    QUERY_FOR,
    Adjustment,
    AllTiersFailed,
    Bar,
    BarsQuery,
    BudgetError,
    BudgetExhausted,
    BudgetUnavailable,
    Capability,
    ChainMisconfigured,
    ContractViolation,
    DeadSymbol,
    ExhaustedEvent,
    FailureReason,
    FallbackChain,
    FetchContext,
    Fetcher,
    Hooks,
    InstrumentStatus,
    PaginationDrift,
    Provider,
    ProviderMisconfigured,
    RateLimited,
    Receipt,
    TierFailure,
    Unverified,
    VendorError,
)
from market_ports.chain import classify
from market_ports.errors import verdict
from market_ports_tests.conftest import T0

Q = BarsQuery.daily(["AAA", "BBB", "CCC"], dt.date(2030, 1, 2), dt.date(2030, 1, 3))
PARAMS = Q.model_dump()


class _Bars(Fetcher[BarsQuery, Bar]):
    query_model: ClassVar[type[BaseModel]] = BarsQuery

    def __init__(self, answers: dict[str, Any] | Exception, basis: Adjustment = Adjustment.SPLIT) -> None:
        self.answers = answers
        self.basis = basis
        self.asked: list[tuple[str, ...]] = []

    async def extract(self, query: BarsQuery, ctx: FetchContext) -> Any:
        self.asked.append(query.symbols)
        if isinstance(self.answers, Exception):
            raise self.answers
        return {s: self.answers[s] for s in query.symbols if s in self.answers}

    def transform(self, query: BarsQuery, data: Any, receipt: Receipt) -> Sequence[Bar | InstrumentStatus]:
        out: list[Bar | InstrumentStatus] = []
        for s, v in data.items():
            if v == "not_found":
                out.append(
                    InstrumentStatus(
                        symbol=s, vendor_symbol=s, state=v, source=receipt.source, ts_recv=receipt.received_at
                    )
                )
                continue
            out.append(
                Bar(
                    symbol=s,
                    vendor_symbol=s,
                    interval_s=DAILY,
                    ts_event=query.start,
                    trade_date=query.start_date,
                    adjustment=self.basis,
                    close=v,
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                )
            )
        return out


def _tier(name: str, fetcher: _Bars) -> Any:
    return Provider(name=name, has={Capability.BARS_DAILY: fetcher}).bind(client=httpx.AsyncClient(), clock=lambda: T0)


def test_query_for_is_total_over_capability() -> None:
    assert set(QUERY_FOR) == set(Capability)


def test_a_fetcher_with_a_private_query_is_refused_and_a_conforming_one_constructs() -> None:
    class Private(BaseModel):
        symbol: str

    class Own(Fetcher[Private, Bar]):
        query_model: ClassVar[type[BaseModel]] = Private

        async def extract(self, query: Private, ctx: FetchContext) -> Any:
            return {}

        def transform(self, query: Private, data: Any, receipt: Receipt) -> list[Bar]:
            return []

    with pytest.raises(ProviderMisconfigured, match=r"takes .*Private, not the common BarsQuery"):
        Provider(name="p", has={Capability.BARS_DAILY: Own()})
    assert Provider(name="p", has={Capability.BARS_DAILY: _Bars({})}).has


def test_the_daily_range_is_half_open_at_midnight() -> None:
    assert Q.start == dt.datetime(2030, 1, 2, tzinfo=dt.UTC) and Q.end_date == dt.date(2030, 1, 3)
    assert Q.contains(Q.start) and not Q.contains(Q.end)
    with pytest.raises(ValidationError, match="after `start`"):
        BarsQuery.daily(["A"], dt.date(2030, 1, 2), dt.date(2030, 1, 2))
    with pytest.raises(ValidationError, match="00:00 UTC"):
        BarsQuery(symbols=("A",), start="2030-01-02T14:30:00Z", end="2030-01-03T00:00:00Z", interval_s=DAILY)
    assert BarsQuery(
        symbols=("a", "a"), start="2030-01-02T14:30:00Z", end="2030-01-02T15:00:00Z", interval_s=60
    ).symbols == ("A",)


def test_a_chain_refuses_mixed_bases_unless_rows_are_kept_per_source() -> None:
    split, div = _tier("split", _Bars({})), _tier("div", _Bars({}, Adjustment.SPLIT_DIV))
    with pytest.raises(ChainMisconfigured, match=r"differ in price basis \(split=split, div=split_div\)"):
        FallbackChain(Capability.BARS_DAILY, [split, div])
    assert FallbackChain(Capability.BARS_DAILY, [split, div], mixed_basis="per_source").tiers
    assert FallbackChain(Capability.BARS_DAILY, [split, _tier("other", _Bars({}))]).tiers
    with pytest.raises(ChainMisconfigured, match="at least one tier"):
        FallbackChain(Capability.BARS_DAILY, [])


async def test_per_symbol_fallback_asks_the_next_tier_for_exactly_the_missing_symbol() -> None:
    first, second = _Bars({"AAA": "1", "BBB": "2"}), _Bars({"AAA": "9", "CCC": "3"})
    result = await FallbackChain(Capability.BARS_DAILY, [_tier("a", first), _tier("b", second)]).fetch(PARAMS)
    assert second.asked == [("CCC",)]
    assert dict(result.tiers) == {"AAA": 0, "BBB": 0, "CCC": 1} and result.tier == 1 and result.provider == "b"
    assert [(r.symbol, r.source) for r in result.rows] == [("AAA", "a"), ("BBB", "a"), ("CCC", "b")]
    assert result.missing == () and [f.reason for f in result.failures] == [FailureReason.EMPTY]


async def test_a_symbol_no_tier_answers_is_missing_with_its_status() -> None:
    first, second = _Bars({"AAA": "1", "CCC": "not_found"}), _Bars({"CCC": "not_found"})
    result = await FallbackChain(Capability.BARS_DAILY, [_tier("a", first), _tier("b", second)]).fetch(PARAMS)
    assert result.missing == ("BBB", "CCC") and dict(result.tiers) == {"AAA": 0}
    assert [type(r).__name__ for r in result.rows] == ["Bar", "InstrumentStatus"]
    assert [f.reason for f in result.failures] == [FailureReason.EMPTY, FailureReason.EMPTY]


async def test_all_or_nothing_when_asked() -> None:
    first, second = _Bars({"AAA": "1"}), _Bars({"CCC": "3"})
    result = await FallbackChain(
        Capability.BARS_DAILY, [_tier("a", first), _tier("b", second)], per_symbol=False
    ).fetch(PARAMS)
    assert result.tier == 0 and second.asked == [] and dict(result.tiers) == {}


@pytest.mark.parametrize(
    ("errors", "want"),
    [
        ([{}, {}], "empty"),
        ([{"AAA": "not_found", "BBB": "not_found", "CCC": "not_found"}, {}], "empty"),
        ([{}, VendorError("b", "down")], "blind"),
        ([Unverified("a", "no evidence"), {}], "blind"),
        ([RateLimited("a", "q", 400, 1.0), BudgetExhausted("x")], "blind"),
        ([BudgetUnavailable("store down"), {}], "blind"),
        ([{}, ContractViolation("b", "bars_daily", "x")], "broken"),
        ([PaginationDrift("a", "bars_daily", "short"), {}], "broken"),
    ],
)
async def test_the_verdict_of_an_exhausted_chain(errors: list[Any], want: str) -> None:
    seen: list[ExhaustedEvent] = []
    tiers = [_tier(n, _Bars(e)) for n, e in zip("ab", errors, strict=True)]
    with pytest.raises(AllTiersFailed) as info:
        await FallbackChain(Capability.BARS_DAILY, tiers, hooks=Hooks(on_exhausted=seen.append)).fetch(PARAMS)
    assert info.value.verdict == want and f"({want})" in str(info.value)
    assert [(e.verdict, len(e.failures)) for e in seen] == [(want, 2)]  # exactly once
    assert info.value.missing == ("AAA", "BBB", "CCC")


def test_one_classification_per_failure() -> None:
    assert classify(RateLimited("p", "q")) is FailureReason.RATE_LIMITED
    assert classify(DeadSymbol("p", "AAA")) is FailureReason.DEAD_SYMBOL
    assert classify(RuntimeError("x")) is FailureReason.ERROR
    assert classify(BudgetExhausted("x")) is FailureReason.BUDGET
    assert classify(BudgetUnavailable("store down")) is FailureReason.BUDGET
    assert issubclass(BudgetExhausted, BudgetError) and issubclass(BudgetUnavailable, BudgetError)
    assert verdict([]) == "blind"
    assert verdict([TierFailure(0, "p", FailureReason.QUERY, "")]) == "broken"
    assert str(DeadSymbol("p", "AAA")) == "p: AAA: no such symbol"


def test_the_budget_tree_is_the_shared_one() -> None:
    """Ours are MarketPortsError AND the shared types; a foreign budget's shared refusal is BUDGET too."""
    from market_ports import MarketPortsError
    from market_ports.hooks import QuotaEvent
    from market_ports.http import Budget

    for ours, shared in (
        (BudgetExhausted, primitives_kit.BudgetExhausted),
        (BudgetUnavailable, primitives_kit.BudgetUnavailable),
    ):
        assert issubclass(ours, shared) and issubclass(ours, MarketPortsError)

    class ForeignUnavailable(RuntimeError, primitives_kit.BudgetUnavailable):
        pass

    assert classify(ForeignUnavailable("store down")) is FailureReason.BUDGET
    assert classify(primitives_kit.BudgetExhausted("full")) is FailureReason.BUDGET
    assert QuotaEvent is primitives_kit.QuotaReading and Budget is primitives_kit.RateBudget


class _ForeignUnavailable(RuntimeError, primitives_kit.BudgetUnavailable):
    """Another library's budget error: its own base, plus the shared type (no MarketPortsError)."""


async def test_a_foreign_budget_refusal_falls_through_to_the_next_tier() -> None:
    """The chain does not merely classify a shared refusal: it records BUDGET and asks the next tier."""
    second = _Bars({"AAA": "1", "BBB": "2", "CCC": "3"})
    chain = FallbackChain(
        Capability.BARS_DAILY, [_tier("a", _Bars(_ForeignUnavailable("store down"))), _tier("b", second)]
    )
    result = await chain.fetch(PARAMS)
    assert result.tier == 1 and second.asked
    assert [f.reason for f in result.failures] == [FailureReason.BUDGET]


async def test_only_foreign_budget_refusals_exhaust_the_chain_blind() -> None:
    tiers = [_tier(n, _Bars(primitives_kit.BudgetExhausted("full"))) for n in "ab"]
    with pytest.raises(AllTiersFailed) as info:
        await FallbackChain(Capability.BARS_DAILY, tiers).fetch(PARAMS)
    assert info.value.verdict == "blind"
