from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from market_ports import Capability, ContractViolation, Fetcher, Hooks, Quote, Receipt
from market_ports.errors import FetcherDefinitionError
from market_ports.hooks import ContractViolationEvent
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0
from market_ports_tests.toy.adapter import BASE, TOY, QuotesQuery, ToyQuotes


class Q(BaseModel):
    symbol: str


def test_a_fetcher_without_extract_is_refused_at_class_creation() -> None:
    with pytest.raises(FetcherDefinitionError, match="extract"):

        class NoExtract(Fetcher[Q, Quote]):
            query_model = Q

            def transform(self, query: Q, data: Any, receipt: Receipt) -> Sequence[Quote]:
                return []


def test_a_fetcher_without_transform_is_refused_at_class_creation() -> None:
    with pytest.raises(FetcherDefinitionError, match="transform"):

        class NoTransform(Fetcher[Q, Quote]):
            query_model = Q

            async def extract(self, query: Q, ctx: Any) -> Any:
                return None


def test_a_fetcher_without_a_query_model_is_refused() -> None:
    with pytest.raises(FetcherDefinitionError, match="query_model"):

        class NoModel(Fetcher[Q, Quote]):
            async def extract(self, query: Q, ctx: Any) -> Any:
                return None

            def transform(self, query: Q, data: Any, receipt: Receipt) -> Sequence[Quote]:
                return []


def test_an_abstract_intermediate_base_is_allowed_and_its_children_are_checked() -> None:
    class Base(Fetcher[Q, Quote], abstract=True):
        query_model = Q

        def transform(self, query: Q, data: Any, receipt: Receipt) -> Sequence[Quote]:
            return []

    with pytest.raises(FetcherDefinitionError, match="extract"):

        class Child(Base):
            pass


def test_transform_query_validates_parameters() -> None:
    f = ToyQuotes()
    assert f.transform_query({"symbols": ["aaa"]}) == QuotesQuery(symbols=["AAA"])
    with pytest.raises(ValidationError):
        f.transform_query({"symbols": []})
    with pytest.raises(ValidationError):
        f.transform_query({"symbols": ["A"], "unknown": 1})


def test_streaming_is_optional() -> None:
    assert not ToyQuotes.supports_stream()
    with pytest.raises(NotImplementedError, match="does not stream"):
        ToyQuotes().stream(QuotesQuery(symbols=["A"]), None)  # type: ignore[arg-type]


async def test_fetch_runs_the_three_steps(clock: Any) -> None:
    client, rec = replay_client(
        {("GET", "/v0/quotes"): {"data": [{"sym": "AAA", "bid": 1.25, "ask": 1.5, "t": 1893596400}]}}
    )
    bound = TOY.bind(credentials={"token": "t0k"}, client=client, clock=clock)
    rows = await bound.fetch(Capability.QUOTES, {"symbols": ["aaa"]})
    assert [r.model_dump(include={"symbol", "bid", "source", "ts_recv"}) for r in rows] == [
        {"symbol": "AAA", "bid": __import__("decimal").Decimal("1.25"), "source": "toy", "ts_recv": T0}
    ]
    sent = rec.requests[0]
    assert str(sent.url) == f"{BASE}/v0/quotes?symbols=AAA"
    assert sent.headers["Authorization"] == "Bearer t0k"


async def test_drift_raises_contract_violation_and_tells_the_hook(clock: Any) -> None:
    seen: list[ContractViolationEvent] = []
    client, _ = replay_client({("GET", "/v0/quotes"): {"data": [{"symbol": "AAA"}]}})
    bound = TOY.bind(
        credentials={"token": "x"}, client=client, clock=clock, hooks=Hooks(on_contract_violation=seen.append)
    )
    with pytest.raises(ContractViolation, match=r"data\.0\.sym") as info:
        await bound.fetch(Capability.QUOTES, {"symbols": ["AAA"]})
    assert info.value.provider == "toy" and info.value.capability == "quotes"
    assert seen == [ContractViolationEvent("toy", "quotes", info.value.detail)]
    assert "AAA" not in info.value.detail  # the detail never echoes the payload
