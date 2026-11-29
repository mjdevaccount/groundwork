"""HTTP plumbing every fetcher shares: retries (stamina), rate budgets (pyrate-limiter), JSON.

- `RetryPolicy` decides, per exception, whether to retry and how long to wait. A 429 that carries
  `Retry-After` waits what the vendor asked (capped); other retryable failures use stamina's
  exponential backoff with jitter.
- `Budget` is a Protocol: anything with `acquire(weight) -> seconds waited` and
  `observe(QuotaEvent)`. `LimiterBudget` is the in-library one over a `pyrate_limiter.Limiter`
  (in-memory per process, or any `AbstractBucket`); an application whose processes share one
  vendor account passes its own shared implementation.
- A `ThrottleDetector` recognises a vendor's quota refusal in any response, whatever its status
  (some vendors refuse with a 400), and turns it into `RateLimited`, retried after the wait the
  vendor named.
- `FetchContext` is what a fetcher's `extract` receives: the client, credentials, budget, retry
  policy, hooks and clock of one bound provider. A response body is read under `max_body` bytes
  (`MAX_BODY_BYTES` by default, counted as it decodes): a wrong or hostile response fails as a
  `VendorError`, not as memory.
- `cached_transport` (extra `cache`) is an RFC 9111 cache for slow reference endpoints. Never put
  it in front of quotes.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import httpx
import stamina
from pydantic import SecretStr
from pyrate_limiter import AbstractBucket, InMemoryBucket, Limiter, Rate

import primitives_kit
from market_ports.errors import BudgetExhausted, MissingCredential, RateLimited, VendorError
from market_ports.hooks import AttemptFailedEvent, Hooks, LimiterWaitEvent, QuotaEvent

if TYPE_CHECKING:
    from hishel import AsyncBaseStorage

__all__ = [
    "MAX_BODY_BYTES",
    "MAX_REDIRECTS",
    "NO_RETRY",
    "Budget",
    "FetchContext",
    "LimiterBudget",
    "ResponseObserver",
    "RetryPolicy",
    "ThrottleDetector",
    "cached_transport",
    "decode_json",
    "utcnow",
]

#: Called with every HTTP response a bound provider receives, retried or not (quota headers).
type ResponseObserver = Callable[["FetchContext", httpx.Response], None]

#: Seconds to wait when THIS response is the vendor's quota refusal, else None. Called with the
#: response and the bound clock's current time (the same clock as `ts_recv`, so a reset the
#: vendor states is judged against one notion of now). Runs on every response, any status, before
#: the status is judged. 0.0 means the refusal's window has already reset: retry now.
type ThrottleDetector = Callable[[httpx.Response, dt.datetime], float | None]


_log = logging.getLogger("market_ports.hooks")


def utcnow() -> dt.datetime:
    """The current time, aware, in UTC. The default `FetchContext.clock`."""
    return dt.datetime.now(dt.UTC)


def decode_json(content: bytes | str) -> Any:
    """Parse a JSON body keeping every non-integer number as an exact `Decimal`.

    Raises:
        ValueError: the body is not JSON.
    """
    return json.loads(content, parse_float=Decimal)


def _retry_after_seconds(value: str | None, now: dt.datetime) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return max(0.0, (when - now).total_seconds())


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """When and how long to retry one HTTP request (executed by `stamina`).

    Attributes:
        attempts: total attempts including the first (1 = never retry).
        timeout: the most seconds all attempts together may take.
        wait_initial: backoff before the first retry. Then x `wait_exp_base` per retry.
        wait_max: the longest exponential backoff.
        wait_jitter: the most random jitter added to an exponential backoff.
        wait_exp_base: the exponential base.
        retry_statuses: HTTP statuses that are retried. Leave 429 out for a quota-limited vendor
            whose caller already runs on its own cadence.
        retry_after_max: the longest `Retry-After` honoured; a longer request waits this long.
        retry_transport_errors: retry connect/read/write failures and timeouts.
        retry_quota_refusals: retry a `RateLimited` (a `ThrottleDetector` recognised the vendor's
            quota refusal) after the vendor's stated wait. Independent of `retry_statuses`: the
            refusal may arrive under any status.
    """

    attempts: int = 3
    timeout: float = 30.0
    wait_initial: float = 0.5
    wait_max: float = 5.0
    wait_jitter: float = 0.5
    wait_exp_base: float = 2.0
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    retry_after_max: float = 30.0
    retry_transport_errors: bool = True
    retry_quota_refusals: bool = True

    def backoff(self, exc: BaseException) -> bool | float:
        """The stamina backoff hook: False = do not retry, True = default backoff, float = wait this.

        A retryable 429 with a parsable `Retry-After` (seconds or an HTTP date) returns the
        vendor's wait, capped at `retry_after_max`. `RateLimited` (a `ThrottleDetector` saw a
        quota refusal) waits the vendor's `retry_after_s` (0.0 = now; only None takes the
        default backoff), capped likewise, and counts against `attempts`; it is retried only when
        `retry_quota_refusals`.
        """
        if isinstance(exc, RateLimited):
            if not self.retry_quota_refusals:
                return False
            return True if exc.retry_after_s is None else min(exc.retry_after_s, self.retry_after_max)
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status not in self.retry_statuses:
                return False
            if status == 429:
                wait = _retry_after_seconds(exc.response.headers.get("Retry-After"), utcnow())
                if wait is not None:
                    return min(wait, self.retry_after_max)
            return True
        return self.retry_transport_errors and isinstance(exc, httpx.TransportError)


#: One attempt, never retried.
NO_RETRY = RetryPolicy(attempts=1)


#: A rate budget: requests wait here for a permit before they are sent. It is
#: `primitives_kit.RateBudget`: `async acquire(weight) -> seconds waited`, raising `BudgetExhausted`
#: (no permit in time) or `BudgetUnavailable` (its store could not answer), and
#: `observe(QuotaEvent)`, which may do nothing and never raises.
Budget = primitives_kit.RateBudget


class LimiterBudget:
    """A `Budget` over a `pyrate_limiter.Limiter`.

    Build one with `LimiterBudget.in_memory(rates)` for a single process, or
    `LimiterBudget(limiter_or_bucket)` over a shared bucket.

    Args:
        limiter: a `Limiter`, or any `pyrate_limiter.AbstractBucket` (wrapped in a `Limiter`).
        key: the bucket item name (one budget can serve several keys of one bucket).
        max_wait: the most seconds to wait for a permit; None waits as long as it takes.
    """

    def __init__(
        self, limiter: Limiter | AbstractBucket, *, key: str = "default", max_wait: float | None = None
    ) -> None:
        self.limiter: Limiter = limiter if isinstance(limiter, Limiter) else Limiter(limiter)
        self.key: str = key
        self.max_wait: float | None = max_wait

    @classmethod
    def in_memory(cls, rates: Sequence[Rate], *, key: str = "default", max_wait: float | None = None) -> LimiterBudget:
        """A per-process budget over `rates` (e.g. `[Rate(120, Duration.MINUTE)]`)."""
        return cls(InMemoryBucket(list(rates)), key=key, max_wait=max_wait)

    async def acquire(self, weight: int = 1) -> float:
        """Wait for `weight` permits; return the seconds waited.

        Raises:
            BudgetExhausted: no permit within `max_wait`.
        """
        start = time.monotonic()
        timeout: float = -1 if self.max_wait is None else self.max_wait
        granted = await self.limiter.try_acquire_async(self.key, weight=weight, blocking=True, timeout=timeout)
        waited = time.monotonic() - start
        if not granted:
            raise BudgetExhausted(f"no rate-budget permit for {self.key!r} within {self.max_wait}s")
        return waited

    def observe(self, quota: QuotaEvent) -> None:
        """A local sliding window does not resynchronise to the vendor's count: does nothing."""


@dataclass(frozen=True, slots=True)
class _Body:
    params: Mapping[str, Any] | None
    headers: Mapping[str, str] | None
    data: Mapping[str, Any] | None
    redirect_hosts: frozenset[str]


#: The most redirects one request follows.
MAX_REDIRECTS = 5

#: The default cap on one response body, in bytes after content decoding (what memory holds; a
#: compressed body is counted as it inflates, so a decompression bomb stops at the cap). Far above
#: any market-data payload; it exists so a wrong or hostile response is refused instead of
#: exhausting memory.
MAX_BODY_BYTES = 64 * 1024 * 1024

#: Statuses whose response carries no body whatever its `Content-Length` says.
_NO_BODY = frozenset({204, 304})


class _BodyTooLarge(Exception):
    def __init__(self, size: int) -> None:
        super().__init__(size)
        self.size = size


@dataclass(frozen=True, slots=True, kw_only=True)
class FetchContext:
    """Everything one bound provider's fetchers need at call time.

    Attributes:
        provider: the provider's name (stamped as `source` on every row).
        client: the HTTP client requests go through.
        credentials: the provider's credentials by name, kept as `SecretStr`.
        budget: the rate budget requests wait on, or None for no limit.
        retry: the retry policy.
        hooks: the telemetry callbacks.
        clock: returns the current aware UTC time (`ts_recv`).
        observe: called with every response received (e.g. to read quota headers).
        throttle: recognises the vendor's quota refusal in a response (`RateLimited`).
        redirect_hosts: the hosts a 3xx may send a request on to, over https only; empty = a
            redirect is a non-2xx status like any other.
        max_body: the most bytes one response body may hold once decoded; None = no cap. A body
            over it is a `VendorError`, never retried. It bounds `request` (and so `get_json` /
            `post_json`); a fetcher whose vendor library makes its own requests is outside it.
    """

    provider: str
    client: httpx.AsyncClient
    credentials: Mapping[str, SecretStr] = field(default_factory=lambda: MappingProxyType({}))
    budget: Budget | None = None
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    hooks: Hooks = field(default_factory=Hooks)
    clock: Callable[[], dt.datetime] = utcnow
    observe: ResponseObserver | None = None
    throttle: ThrottleDetector | None = None
    redirect_hosts: frozenset[str] = frozenset()
    max_body: int | None = MAX_BODY_BYTES

    def credential(self, name: str) -> str:
        """The plain value of credential `name`.

        Raises:
            MissingCredential: the provider was bound without it.
        """
        try:
            return self.credentials[name].get_secret_value()
        except KeyError:
            raise MissingCredential(f"{self.provider}: credential {name!r} was not supplied") from None

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        """Send one request through the budget and the retry policy; return a 2xx response.

        Args:
            method: the HTTP method.
            url: the absolute URL.
            params: query parameters.
            headers: request headers.
            data: a form body.

        A 3xx is followed only to `redirect_hosts`, over https, at most `MAX_REDIRECTS` hops,
        each one budgeted; any other redirect is refused before a second request is sent. Each
        body is read under `max_body`.

        A failed status is raised with the URL's path only, never its query string, so a
        credential a vendor takes as a query parameter cannot reach a log through the error.

        Raises:
            RateLimited: the vendor refused for quota (after the policy's retries).
            VendorError: a non-2xx status the policy does not retry (or still failing after the
                last attempt), a transport failure after the last attempt, any other request
                error, a redirect off `redirect_hosts`, off https or past `MAX_REDIRECTS`, or a
                body over `max_body`.
            BudgetExhausted: the budget granted no permit within its `max_wait`.
        """
        policy = self.retry
        try:
            async for attempt in stamina.retry_context(
                on=policy.backoff,
                attempts=policy.attempts,
                timeout=policy.timeout,
                wait_initial=policy.wait_initial,
                wait_max=policy.wait_max,
                wait_jitter=policy.wait_jitter,
                wait_exp_base=policy.wait_exp_base,
            ):
                with attempt:
                    response = await self._attempt(
                        attempt.num, method, url, _Body(params, headers, data, self.redirect_hosts)
                    )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise VendorError(self.provider, f"HTTP {status} from {exc.request.url.path}", status) from exc
        except httpx.RequestError as exc:
            raise VendorError(self.provider, f"{type(exc).__name__} on {url.split('?', maxsplit=1)[0]}") from exc
        return response

    def report_quota(self, event: QuotaEvent) -> None:
        """Hand a vendor's quota report to the hooks and to the budget (which may resynchronise)."""
        self.hooks.quota(event)
        if self.budget is not None:
            try:
                self.budget.observe(event)
            except Exception:
                _log.warning("market-ports budget.observe raised; the fetch continues", exc_info=True)

    async def acquire_permit(self) -> None:
        """Wait on the budget for one permit and report the wait; a no-op without a budget.

        For a fetcher whose vendor library makes its own requests outside `request`.

        Raises:
            BudgetExhausted: as `Budget.acquire`.
        """
        if self.budget is not None:
            waited = await self.budget.acquire()
            self.hooks.limiter_wait(LimiterWaitEvent(self.provider, waited))

    async def _attempt(self, num: int, method: str, url: str, body: _Body) -> httpx.Response:
        await self.acquire_permit()
        try:
            request = self.client.build_request(method, url, params=body.params, headers=body.headers, data=body.data)
            response = await self._send(num, request)
            hops = 0
            while body.redirect_hosts and (nxt := response.next_request) is not None:
                self._observe(response)
                self._check_redirect(response, nxt, body.redirect_hosts, hops := hops + 1)
                await self.acquire_permit()
                response = await self._send(num, nxt)
        except httpx.RequestError as exc:
            self.hooks.attempt_failed(AttemptFailedEvent(self.provider, num, None, type(exc).__name__))
            raise
        except (UnicodeError, httpx.InvalidURL) as exc:
            # The request could not be BUILT (a header that is not ASCII, a URL httpx rejects).
            # Never retried, and raised without the cause: a UnicodeEncodeError's `object` is the
            # whole header value, a credential included.
            name = type(exc).__name__
            self.hooks.attempt_failed(AttemptFailedEvent(self.provider, num, None, name))
            raise VendorError(
                self.provider, f"{name}: the request to {url.split('?', maxsplit=1)[0]} could not be encoded"
            ) from None
        self._observe(response)
        wait = self.throttle(response, self.clock()) if self.throttle is not None else None
        if wait is not None:
            status = response.status_code
            self.hooks.attempt_failed(AttemptFailedEvent(self.provider, num, status, "RateLimited"))
            raise RateLimited(self.provider, f"quota refusal from {response.request.url.path}", status, wait)
        if not response.is_success:
            status = response.status_code
            self.hooks.attempt_failed(AttemptFailedEvent(self.provider, num, status, "HTTPStatusError"))
            # httpx's own message embeds the full URL, query string included; retry loggers
            # (stamina logs `repr(exc)`) would write a query-string credential to the log.
            raise httpx.HTTPStatusError(
                f"HTTP {status} from {response.request.url.path}", request=response.request, response=response
            )
        return response

    async def _send(self, num: int, request: httpx.Request) -> httpx.Response:
        """Send `request` and read its body under `max_body` (refused, never retried, when over).

        The body is counted as it decodes, so a compressed body is held to the cap on what it
        inflates to. A declared `Content-Length` over the cap is refused before any of it is read
        (not for a HEAD, a 204 or a 304: those carry no body). An over-cap response still reaches
        the observer (its quota headers count), and its connection is released.
        """
        response = await self.client.send(request, stream=True, follow_redirects=False)
        try:
            if self.max_body is None:
                await response.aread()
            else:
                body = await self._read_capped(request, response, self.max_body)
                response._content = body  # pyright: ignore[reportPrivateUsage]  # as `aread` stores it
        except _BodyTooLarge as exc:
            self._observe(response)
            self.hooks.attempt_failed(AttemptFailedEvent(self.provider, num, response.status_code, "BodyTooLarge"))
            raise VendorError(
                self.provider,
                f"a body of {exc.size}+ bytes from {request.url.path}, over the {self.max_body} byte cap",
                response.status_code,
            ) from None
        finally:
            await response.aclose()
        return response

    @staticmethod
    async def _read_capped(request: httpx.Request, response: httpx.Response, cap: int) -> bytes:
        declared = response.headers.get("content-length", "")
        has_body = request.method != "HEAD" and response.status_code not in _NO_BODY
        if has_body and declared.isascii() and declared.isdigit() and int(declared) > cap:
            raise _BodyTooLarge(int(declared))
        chunks: list[bytes] = []
        seen = 0
        async for chunk in response.aiter_bytes():
            seen += len(chunk)
            if seen > cap:
                raise _BodyTooLarge(seen)
            chunks.append(chunk)
        return b"".join(chunks)

    def _check_redirect(self, response: httpx.Response, nxt: httpx.Request, hosts: frozenset[str], hop: int) -> None:
        # Refused redirects raise `VendorError` directly: never retried (the vendor would only
        # send the same Location again), and the message names the target host, never its query.
        where = response.request.url.path
        if hop > MAX_REDIRECTS:
            problem = f"more than {MAX_REDIRECTS} redirects"
        elif nxt.url.scheme != "https" or nxt.url.host not in hosts:
            problem = f"a redirect to {nxt.url.scheme}://{nxt.url.host}, off the allowed https hosts"
        else:
            return
        self.hooks.attempt_failed(AttemptFailedEvent(self.provider, hop, response.status_code, "RedirectRefused"))
        raise VendorError(self.provider, f"{problem} from {where}", response.status_code)

    def _observe(self, response: httpx.Response) -> None:
        if self.observe is None:
            return
        try:
            self.observe(self, response)
        except Exception:
            _log.warning("market-ports response observer raised; the fetch continues", exc_info=True)

    async def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """GET `url` and decode its JSON body with exact decimals (`decode_json`).

        Raises:
            VendorError: as `request`, or the body is not JSON.
            BudgetExhausted: as `request`.
        """
        response = await self.request("GET", url, params=params, headers=headers)
        return self._decode(response)

    async def post_json(
        self, url: str, *, data: Mapping[str, Any] | None = None, headers: Mapping[str, str] | None = None
    ) -> Any:
        """POST a form to `url` and decode its JSON body. Raises as `get_json`."""
        return self._decode(await self.request("POST", url, data=data, headers=headers))

    def _decode(self, response: httpx.Response) -> Any:
        try:
            return decode_json(response.content)
        except ValueError as exc:
            path = response.request.url.path
            raise VendorError(self.provider, f"non-JSON body from {path}", response.status_code) from exc


def cached_transport(
    next_transport: httpx.AsyncBaseTransport | None = None, *, storage: AsyncBaseStorage | None = None
) -> httpx.AsyncBaseTransport:
    """An RFC 9111 caching transport (hishel) for slow reference endpoints. Needs extra `cache`.

    Use it for definitions and calendars that change daily at most. Never for quotes: a cached
    quote is a stale quote with a fresh `ts_recv`.

    RFC 9111 is passed explicitly (`rfc=True`): hishel 2.0's own default ignores `Cache-Control`
    and keeps every GET until the storage's TTL, which is none by default, so a vendor's
    `no-store` or `max-age` would be ignored and a reference read would never refresh.

    Args:
        next_transport: the transport to cache in front of (default: a plain `httpx.AsyncHTTPTransport`).
        storage: a hishel storage (default: hishel's own default).

    Raises:
        ImportError: the `cache` extra is not installed.
    """
    try:
        from hishel.httpx import AsyncCacheTransport
    except ImportError as exc:
        raise ImportError("cached_transport needs the `cache` extra: pip install 'market-ports[cache]'") from exc
    return AsyncCacheTransport(next_transport or httpx.AsyncHTTPTransport(), storage=storage, rfc=True)
