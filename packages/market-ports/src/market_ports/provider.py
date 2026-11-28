"""`Provider`: a vendor's name, the credentials it needs and the capabilities it serves.

A `Provider` is a static description, safe to declare at import time and to register through the
plugin registry. `Provider.bind(...)` attaches the run-time pieces (credentials, HTTP client, rate
budget, retry policy, hooks, clock) and returns a `BoundProvider`, which is what fetches and what a
`FallbackChain` holds as one tier.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Self

import httpx
from pydantic import SecretStr
from pyrate_limiter import Rate

from market_ports.capabilities import Capability
from market_ports.credentials import CredentialTransport, QueryCredential, redact_http_logs
from market_ports.errors import CapabilityMissing, InvalidCredential, MissingCredential, ProviderMisconfigured
from market_ports.fetcher import Fetcher
from market_ports.hooks import Hooks
from market_ports.http import (
    MAX_BODY_BYTES,
    Budget,
    FetchContext,
    LimiterBudget,
    ResponseObserver,
    RetryPolicy,
    ThrottleDetector,
    utcnow,
)
from market_ports.models import Adjustment, Row
from market_ports.queries import QUERY_FOR

__all__ = ["BoundProvider", "Provider"]

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

#: The HTTP timeout of a client a `BoundProvider` creates for itself.
DEFAULT_TIMEOUT = httpx.Timeout(20.0)


@dataclass(frozen=True, slots=True)
class Provider:
    """One vendor, ccxt-style: a name and a map of what it `has`.

    Attributes:
        name: lowercase identifier (`[a-z][a-z0-9_]*`); stamped as `source` on every row.
        credential_names: the credentials `bind` requires, by the provider's own names.
        has: each served capability and the fetcher that serves it.
        rates: the vendor's published request budget; the default per-process `Budget`.
        retry: the default retry policy for this vendor.
        observe: called with every HTTP response (e.g. to report quota headers).
        description: one line for humans.
        query_credentials: credentials the vendor takes in the query string; `bind` adds them in
            the transport of the client it creates, so no logged or returned URL carries them, and
            installs a `RedactQueryFilter` for their names on the `httpx` / `httpcore` loggers.
        throttle: recognises the vendor's quota refusal in a response (`RateLimited`).
        redirect_hosts: the hosts a 3xx may send a request on to (https only); empty = none.
        max_body: the most bytes one response body may hold once decoded (`MAX_BODY_BYTES` by
            default); None = no cap. It bounds `FetchContext.request`; a fetcher whose vendor
            library makes its own requests is outside it.

    Every fetcher in `has` takes its capability's ONE query model
    (`market_ports.queries.QUERY_FOR`), so any providers serving a capability answer the same
    parameters in one `FallbackChain`.

    Raises:
        ProviderMisconfigured: a malformed name, a `has` key that is not a `Capability`, a
            fetcher whose `query_model` is not its capability's common query, or a query
            credential naming a credential not in `credential_names`.
        TypeError: a `has` value that is not a `Fetcher`.
    """

    name: str
    credential_names: tuple[str, ...] = ()
    has: Mapping[Capability, Fetcher[Any, Any]] = field(default_factory=lambda: MappingProxyType({}))
    rates: tuple[Rate, ...] = ()
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    observe: ResponseObserver | None = None
    description: str = ""
    query_credentials: tuple[QueryCredential, ...] = ()
    throttle: ThrottleDetector | None = None
    redirect_hosts: frozenset[str] = frozenset()
    max_body: int | None = MAX_BODY_BYTES

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise ProviderMisconfigured(f"provider name {self.name!r} must match {_NAME.pattern}")
        if self.max_body is not None and self.max_body < 1:
            raise ProviderMisconfigured(f"{self.name}: max_body must be a positive byte count or None")
        for cap, fetcher in self.has.items():
            if not isinstance(cap, Capability):
                raise ProviderMisconfigured(f"{self.name}: {cap!r} is not a Capability")
            if not isinstance(fetcher, Fetcher):
                raise TypeError(f"{self.name}/{cap}: {fetcher!r} is not a Fetcher instance")
            common = QUERY_FOR[cap]
            if fetcher.query_model is not common:
                got = fetcher.query_model
                raise ProviderMisconfigured(
                    f"{self.name}/{cap}: {type(fetcher).__qualname__} takes {got.__module__}.{got.__qualname__}, "
                    f"not the common {common.__qualname__}; a vendor knob belongs on the provider factory"
                )
        for qc in self.query_credentials:
            if qc.credential not in self.credential_names:
                raise ProviderMisconfigured(
                    f"{self.name}: query credential {qc.param!r} names unknown {qc.credential!r}"
                )
        object.__setattr__(self, "has", MappingProxyType(dict(self.has)))

    def fetcher(self, capability: Capability) -> Fetcher[Any, Any]:
        """The fetcher serving `capability`.

        Raises:
            CapabilityMissing: this provider does not serve it.
        """
        try:
            return self.has[capability]
        except KeyError:
            raise CapabilityMissing(f"{self.name} does not serve {capability}") from None

    def bind(
        self,
        *,
        credentials: Mapping[str, str | SecretStr] | None = None,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        budget: Budget | None = None,
        retry: RetryPolicy | None = None,
        hooks: Hooks | None = None,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> BoundProvider:
        """Attach run-time pieces and return a fetchable `BoundProvider`.

        Args:
            credentials: every name in `credential_names`, mapped to its value.
            client: the HTTP client; None creates one the `BoundProvider` owns and closes. Refused
                for a provider with `query_credentials` (its credential would ride on the URL
                your client logs): pass `transport` instead.
            transport: the transport of the client `bind` creates (a cache, a proxy, a mock).
            budget: the rate budget; None builds a per-process one from `rates` (no limit if empty).
            retry: overrides the provider's default retry policy.
            hooks: telemetry callbacks.
            clock: the aware UTC clock stamped as `ts_recv`.

        Raises:
            MissingCredential: a name in `credential_names` was not supplied (or is blank).
            InvalidCredential: a credential holds whitespace, a control character or a non-ASCII
                character (surrounding whitespace, a file's trailing newline, is stripped first).
            ValueError: both `client` and `transport`, or `client` for a provider with
                `query_credentials`.
        """
        given = dict(credentials or {})
        secrets: dict[str, SecretStr] = {}
        for name in self.credential_names:
            value = given.get(name)
            plain = value.get_secret_value() if isinstance(value, SecretStr) else value
            if not plain or not plain.strip():
                raise MissingCredential(f"{self.name}: credential {name!r} was not supplied")
            secrets[name] = SecretStr(_usable(self.name, name, plain))
        if client is not None and (transport is not None or self.query_credentials):
            why = "its query-string credentials" if self.query_credentials else "a transport"
            raise ValueError(f"{self.name}: pass `transport=`, not `client=`, for {why}")
        if client is None:
            inner = transport if transport is not None else httpx.AsyncHTTPTransport()
            if self.query_credentials:
                inner = CredentialTransport(inner, [(qc, secrets[qc.credential]) for qc in self.query_credentials])
                _redact_once(qc.param for qc in self.query_credentials)
            client = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, transport=inner)
            owned = True
        else:
            owned = False
        if budget is None and self.rates:
            budget = LimiterBudget.in_memory(self.rates)
        ctx = FetchContext(
            provider=self.name,
            client=client,
            credentials=MappingProxyType(secrets),
            budget=budget,
            retry=retry or self.retry,
            hooks=hooks or Hooks(),
            clock=clock,
            observe=self.observe,
            throttle=self.throttle,
            redirect_hosts=self.redirect_hosts,
            max_body=self.max_body,
        )
        return BoundProvider(self, ctx, owns_client=owned)


def _usable(provider: str, name: str, plain: str) -> str:
    """The credential with surrounding whitespace stripped; refused unless what is left is printable ASCII.

    A header value is encoded as ASCII: a non-ASCII character (a token pasted in curly quotes)
    fails the encode with an error whose `object` is the whole header, token included.
    """
    value = plain.strip()
    if any(c.isspace() or not c.isprintable() or not c.isascii() for c in value):
        raise InvalidCredential(
            f"{provider}: credential {name!r} holds whitespace, a control character or a non-ASCII character"
        )
    return value


_REDACTED: set[str] = set()


def _redact_once(params: Iterable[str]) -> None:
    new = set(params) - _REDACTED
    if new:
        _REDACTED.update(new)
        redact_http_logs(sorted(new))


class BoundProvider:
    """A provider with its run-time pieces attached: one tier of a `FallbackChain`.

    Use as an async context manager (or call `aclose`) to close a client it created itself.

    Attributes:
        provider: the static description.
        context: what its fetchers receive.
    """

    def __init__(self, provider: Provider, context: FetchContext, *, owns_client: bool = False) -> None:
        self.provider: Provider = provider
        self.context: FetchContext = context
        self._owns_client = owns_client

    @property
    def name(self) -> str:
        """The provider's name."""
        return self.provider.name

    def serves(self, capability: Capability) -> bool:
        """Whether the provider declares `capability`."""
        return capability in self.provider.has

    def basis(self, capability: Capability) -> Adjustment | None:
        """The price basis of the bars it returns for `capability`, fixed when it was built."""
        return self.provider.fetcher(capability).basis

    async def fetch(self, capability: Capability, params: Mapping[str, Any]) -> list[Row]:
        """Fetch `capability` once. Raises as `Fetcher.fetch`, or `CapabilityMissing`."""
        fetcher = self.provider.fetcher(capability)
        rows: list[Row] = await fetcher.fetch(params, self.context, capability=capability.value)
        return rows

    def stream(self, capability: Capability, params: Mapping[str, Any]) -> AsyncIterator[Row]:
        """Stream `capability`. Raises `CapabilityMissing`, or `NotImplementedError` if it cannot stream."""
        fetcher = self.provider.fetcher(capability)
        return fetcher.stream(fetcher.transform_query(params), self.context)

    async def aclose(self) -> None:
        """Close the HTTP client if this object created it."""
        if self._owns_client:
            await self.context.client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
