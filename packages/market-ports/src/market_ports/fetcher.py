"""`Fetcher[Q, R]`: one capability of one provider, in three steps.

1. `transform_query(params)` validates the caller's parameters into the fetcher's query model `Q`.
2. `extract(query, ctx)` (async) talks to the vendor and returns its raw payload.
3. `transform(query, payload, receipt)` turns the payload into rows `R`. A payload that does not
   validate raises pydantic's `ValidationError`, which `fetch` reports to the
   `on_contract_violation` hook and re-raises as `ContractViolation`.

`stream(query, ctx)` is optional, for vendors that push updates over a socket.

The split keeps `transform` pure: the contract kit (`market_ports.testing`) runs it over recorded
payloads with no network. A subclass that defines no `extract` or no `transform`, or no
`query_model`, is refused when the class is created, not when it is first called; pass
`abstract=True` in the class statement for an intermediate base.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, cast

from pydantic import BaseModel, ValidationError

from market_ports.errors import ContractViolation, FetcherDefinitionError
from market_ports.hooks import ContractViolationEvent, DroppedEvent
from market_ports.http import FetchContext
from market_ports.models import Adjustment, Row

__all__ = ["Fetcher", "Receipt", "summarize_validation"]


@dataclass(frozen=True, slots=True)
class Receipt:
    """Where and when a payload came from; `transform` stamps it on every row.

    `transform` also records here what it left out (`drop`): a row it could not build, a field
    it nulled for range. `fetch` reports each reason once to `Hooks.on_dropped`; the contract kit
    compares them with a case's `expect_dropped`.

    Attributes:
        source: the provider name (`Row.source`).
        received_at: when the payload was received (`Row.ts_recv`), aware UTC.
        dropped: count per reason of what `transform` left out.
    """

    source: str
    received_at: dt.datetime
    dropped: dict[str, int] = field(default_factory=dict, compare=False)

    def drop(self, reason: str, count: int = 1) -> None:
        """Record `count` rows (or fields) left out for `reason`. Never silent: see `Hooks.on_dropped`."""
        if count > 0:
            self.dropped[reason] = self.dropped.get(reason, 0) + count


def summarize_validation(exc: ValidationError, limit: int = 3) -> str:
    """A `ValidationError` as one line: where and what for the first `limit` errors, never the input."""
    errs = exc.errors(include_input=False, include_url=False)
    parts = [f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in errs[:limit]]
    more = f" (+{len(errs) - limit} more)" if len(errs) > limit else ""
    return "; ".join(parts) + more


class Fetcher[Q: BaseModel, R: Row]:
    """Base class of every fetcher. Subclass with concrete `Q` and `R`.

    Attributes:
        query_model: the pydantic model `transform_query` validates parameters into; for a
            capability in `market_ports.queries.QUERY_FOR`, exactly that model.
        basis: the price basis of the `Bar` rows it returns (None for non-bar fetchers). An
            instance attribute when a provider factory fixes it at build time.
        reach: how far back before "now" the vendor serves a query's `start`: one span, a span
            per `interval_s` (an interval not listed is unlimited), or None (no limit). A vendor
            fact, read by `market_ports.incremental.reach_for` when planning a window.
    """

    query_model: ClassVar[type[BaseModel]]
    basis: Adjustment | None = None
    reach: ClassVar[Mapping[int, dt.timedelta] | dt.timedelta | None] = None

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if abstract:
            return
        missing = [name for name in ("extract", "transform") if getattr(cls, name) is getattr(Fetcher, name)]
        if missing:
            raise FetcherDefinitionError(f"{cls.__qualname__} does not define {', '.join(missing)}")
        model = getattr(cls, "query_model", None)
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            raise FetcherDefinitionError(f"{cls.__qualname__}.query_model must be a pydantic model class")

    def transform_query(self, params: Mapping[str, Any]) -> Q:
        """Validate the caller's parameters into `Q`.

        Raises:
            pydantic.ValidationError: the parameters do not fit the query model.
        """
        return cast("Q", self.query_model.model_validate(dict(params)))

    async def extract(self, query: Q, ctx: FetchContext) -> Any:
        """Fetch the vendor's raw payload for `query`. Subclasses must override.

        Raises:
            VendorError: the vendor refused or could not be reached.
        """
        raise NotImplementedError  # pragma: no cover - unreachable: refused at class creation

    def transform(self, query: Q, data: Any, receipt: Receipt) -> Sequence[R]:
        """Turn a raw payload into rows. Pure. Subclasses must override.

        Raises:
            pydantic.ValidationError: the payload broke the vendor contract.
        """
        raise NotImplementedError  # pragma: no cover - unreachable: refused at class creation

    def stream(self, query: Q, ctx: FetchContext) -> AsyncIterator[Row]:
        """Yield rows as the vendor pushes them. Optional; see `supports_stream`.

        Raises:
            NotImplementedError: this fetcher does not stream.
        """
        raise NotImplementedError(f"{type(self).__qualname__} does not stream")

    @classmethod
    def supports_stream(cls) -> bool:
        """Whether this fetcher overrides `stream`."""
        return cls.stream is not Fetcher.stream

    def transform_checked(self, query: Q, data: Any, receipt: Receipt, *, capability: str = "") -> list[R]:
        """`transform`, with a contract failure turned into `ContractViolation`.

        Raises:
            ContractViolation: the payload broke the vendor contract.
        """
        try:
            return list(self.transform(query, data, receipt))
        except ValidationError as exc:
            raise ContractViolation(receipt.source, capability, summarize_validation(exc)) from exc

    async def fetch(self, params: Mapping[str, Any], ctx: FetchContext, *, capability: str = "") -> list[R]:
        """Run the three steps once.

        Raises:
            pydantic.ValidationError: `params` do not fit the query model.
            ContractViolation: the payload broke the vendor contract (the hook has been told).
            VendorError: the vendor refused or could not be reached.
            BudgetExhausted: no rate-budget permit in time.
        """
        query = self.transform_query(params)
        try:
            data = await self.extract(query, ctx)
            receipt = Receipt(ctx.provider, ctx.clock())
            rows = self.transform_checked(query, data, receipt, capability=capability)
        except ContractViolation as exc:  # from transform, or a `PaginationDrift` from extract
            ctx.hooks.contract_violation(ContractViolationEvent(exc.provider, exc.capability, exc.detail))
            raise
        for reason, count in sorted(receipt.dropped.items()):
            ctx.hooks.dropped(DroppedEvent(ctx.provider, capability, reason, count))
        return rows
