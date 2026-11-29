from __future__ import annotations

import datetime as dt
import email.utils
import gzip
import re
import sys
import traceback
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import BaseModel
from pyrate_limiter import Duration, InMemoryBucket, Limiter, Rate

from market_ports import (
    Budget,
    BudgetExhausted,
    Capability,
    FallbackChain,
    FetchContext,
    Fetcher,
    Hooks,
    LimiterBudget,
    MissingCredential,
    Provider,
    Quote,
    QuotesQuery,
    RateLimited,
    Receipt,
    RetryPolicy,
    VendorError,
)
from market_ports.hooks import AttemptFailedEvent, LimiterWaitEvent, QuotaEvent
from market_ports.http import MAX_REDIRECTS, NO_RETRY, cached_transport, decode_json
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0
from market_ports_tests.toy.adapter import TOY

URL = "https://v.invalid/x"
TOY_QUOTES = {"data": [{"sym": "ABC", "bid": 1.0, "ask": 1.1, "px": 1.05, "t": 1893596400}]}


def _status_error(status: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", URL)
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(status, headers=headers, request=req))


def test_decode_json_keeps_exact_decimals() -> None:
    assert decode_json(b'{"a": 0.1, "b": 3, "c": 755.0}') == {"a": Decimal("0.1"), "b": 3, "c": Decimal("755.0")}
    with pytest.raises(ValueError, match="Expecting value"):
        decode_json(b"<html>")


class TestRetryPolicy:
    def test_429_honours_retry_after_seconds_capped(self) -> None:
        p = RetryPolicy(retry_after_max=10)
        assert p.backoff(_status_error(429, {"Retry-After": "3"})) == 3.0
        assert p.backoff(_status_error(429, {"Retry-After": "120"})) == 10.0

    def test_429_honours_retry_after_http_date(self) -> None:
        when = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=5)
        wait = RetryPolicy().backoff(_status_error(429, {"Retry-After": email.utils.format_datetime(when)}))
        assert isinstance(wait, float) and 0 < wait <= 5.5

    def test_429_without_a_usable_retry_after_uses_the_default_backoff(self) -> None:
        assert RetryPolicy().backoff(_status_error(429)) is True
        assert RetryPolicy().backoff(_status_error(429, {"Retry-After": "soon"})) is True

    def test_429_is_not_retried_when_left_out(self) -> None:
        assert RetryPolicy(retry_statuses=frozenset({503})).backoff(_status_error(429, {"Retry-After": "1"})) is False

    def test_statuses_and_transport_errors(self) -> None:
        p = RetryPolicy()
        assert p.backoff(_status_error(503)) is True
        assert p.backoff(_status_error(401)) is False
        assert p.backoff(httpx.ConnectTimeout("t")) is True
        assert RetryPolicy(retry_transport_errors=False).backoff(httpx.ConnectTimeout("t")) is False
        assert p.backoff(ValueError("x")) is False


class TestBudget:
    async def test_acquire_returns_the_wait(self) -> None:
        b = LimiterBudget.in_memory([Rate(5, Duration.SECOND)])
        assert await b.acquire() < 0.5
        assert isinstance(b, Budget)  # the Protocol
        b.observe(QuotaEvent("v", 120, 1, 119, None, "/x"))  # a local window ignores the vendor's count

    async def test_a_shared_bucket_is_injected(self) -> None:
        bucket = InMemoryBucket([Rate(1, Duration.MINUTE)])
        a, b = LimiterBudget(bucket, max_wait=0.05), LimiterBudget(Limiter(bucket), max_wait=0.05)
        await a.acquire()
        with pytest.raises(BudgetExhausted):
            await b.acquire()  # the second consumer draws on the same, now empty, bucket


def _ctx(routes: dict[tuple[str, str], Any], **kw: Any) -> tuple[FetchContext, Any]:
    client, rec = replay_client(routes)
    return FetchContext(provider="v", client=client, **kw), rec


class TestFetchContext:
    async def test_retries_a_503_then_succeeds_and_reports_each_failed_attempt(self) -> None:
        failed: list[AttemptFailedEvent] = []
        ctx, rec = _ctx(
            {("GET", "/x"): [httpx.Response(503), httpx.Response(429, headers={"Retry-After": "0"}), {"ok": 1}]},
            hooks=Hooks(on_attempt_failed=failed.append),
        )
        assert await ctx.get_json(URL) == {"ok": 1}
        assert len(rec.requests) == 3
        assert [(e.attempt, e.status) for e in failed] == [(1, 503), (2, 429)]

    async def test_a_non_retryable_status_is_a_vendor_error_at_once(self) -> None:
        ctx, rec = _ctx({("GET", "/x"): httpx.Response(401)})
        with pytest.raises(VendorError, match="HTTP 401") as info:
            await ctx.get_json(URL)
        assert info.value.status == 401 and len(rec.requests) == 1

    async def test_retries_are_bounded_by_the_policy(self) -> None:
        ctx, rec = _ctx({("GET", "/x"): httpx.Response(503)}, retry=RetryPolicy(attempts=2))
        with pytest.raises(VendorError, match="HTTP 503"):
            await ctx.get_json(URL)
        assert len(rec.requests) == 2

    async def test_no_retry_policy(self) -> None:
        ctx, rec = _ctx({("GET", "/x"): httpx.Response(503)}, retry=NO_RETRY)
        with pytest.raises(VendorError):
            await ctx.get_json(URL)
        assert len(rec.requests) == 1

    async def test_transport_failure_is_retried_then_a_vendor_error(self) -> None:
        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        failed: list[AttemptFailedEvent] = []
        ctx, rec = _ctx(
            {("GET", "/x"): boom}, retry=RetryPolicy(attempts=3), hooks=Hooks(on_attempt_failed=failed.append)
        )
        with pytest.raises(VendorError, match="ConnectError") as info:
            await ctx.get_json(URL)
        assert info.value.status is None and len(rec.requests) == 3
        assert {e.status for e in failed} == {None}

    async def test_non_json_body_is_a_vendor_error(self) -> None:
        ctx, _ = _ctx({("GET", "/x"): httpx.Response(200, content=b"<html>")})
        with pytest.raises(VendorError, match="non-JSON"):
            await ctx.get_json(URL)

    async def test_post_json(self) -> None:
        ctx, rec = _ctx({("POST", "/x"): {"id": "abc"}})
        assert await ctx.post_json(URL, data={"a": "1"}) == {"id": "abc"}
        assert rec.requests[0].content == b"a=1"

    async def test_budget_wait_is_reported_per_request(self) -> None:
        waits: list[LimiterWaitEvent] = []
        ctx, _ = _ctx(
            {("GET", "/x"): {"ok": 1}},
            budget=LimiterBudget.in_memory([Rate(10, Duration.SECOND)]),
            hooks=Hooks(on_limiter_wait=waits.append),
        )
        await ctx.get_json(URL)
        await ctx.get_json(URL)
        assert [w.provider for w in waits] == ["v", "v"] and all(w.seconds >= 0 for w in waits)

    async def test_observer_sees_every_response_and_cannot_break_the_fetch(self) -> None:
        seen: list[int] = []

        def observe(ctx: FetchContext, response: httpx.Response) -> None:
            seen.append(response.status_code)
            raise RuntimeError("observer bug")

        ctx, _ = _ctx({("GET", "/x"): [httpx.Response(503), {"ok": 1}]}, observe=observe)
        assert await ctx.get_json(URL) == {"ok": 1}
        assert seen == [503, 200]

    def test_credentials(self) -> None:
        from pydantic import SecretStr

        ctx, _ = _ctx({}, credentials={"token": SecretStr("s3cret")})
        assert ctx.credential("token") == "s3cret"
        assert "s3cret" not in repr(ctx)
        with pytest.raises(MissingCredential, match="other"):
            ctx.credential("other")


def test_cached_transport_wraps_hishel() -> None:
    from hishel.httpx import AsyncCacheTransport

    assert isinstance(cached_transport(), AsyncCacheTransport)


def test_cached_transport_without_the_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "hishel.httpx", None)  # None in sys.modules: import raises
    with pytest.raises(ImportError, match=r"needs the `cache` extra"):
        cached_transport()


async def _gets(cache_control: str, tmp_path: Path) -> int:
    """Two GETs through `cached_transport`; how many reached the upstream."""
    from hishel import AsyncSqliteStorage

    calls = 0

    def upstream(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"n": calls}, headers={"Cache-Control": cache_control})

    storage = AsyncSqliteStorage(database_path=tmp_path / "cache.db")
    try:
        transport = cached_transport(httpx.MockTransport(upstream), storage=storage)
        async with httpx.AsyncClient(transport=transport, base_url="https://ref.test") as client:
            for _ in range(2):
                (await client.get("/defs")).raise_for_status()
    finally:
        await storage.close()
    return calls


async def test_cached_transport_serves_a_fresh_response_from_cache(tmp_path: Path) -> None:
    assert await _gets("max-age=600", tmp_path) == 1


async def test_cached_transport_honours_no_store(tmp_path: Path) -> None:
    """RFC 9111, not hishel 2.0's default (which ignores headers and keeps an entry forever)."""
    assert await _gets("no-store", tmp_path) == 2


class TestRequestShape:
    async def test_a_refusal_names_the_path_never_the_query(self) -> None:
        ctx, _ = _ctx({("GET", "/x"): httpx.Response(403)})
        with pytest.raises(VendorError) as info:
            await ctx.get_json(URL, params={"api_key": "s3cret"})
        cause = info.value.__cause__
        assert isinstance(cause, httpx.HTTPStatusError) and str(cause) == "HTTP 403 from /x"
        assert "s3cret" not in str(info.value)

    async def test_a_redirect_is_a_status_unless_its_host_is_listed(self) -> None:
        routes = {
            ("GET", "/x"): httpx.Response(307, headers={"Location": "https://v.invalid/y"}),
            ("GET", "/y"): {"ok": 1},
        }
        ctx, rec = _ctx(routes, retry=NO_RETRY)
        with pytest.raises(VendorError, match="HTTP 307") as info:
            await ctx.get_json(URL)
        assert info.value.status == 307 and [r.url.path for r in rec.requests] == ["/x"]
        ctx, rec = _ctx(routes, retry=NO_RETRY, redirect_hosts=frozenset({"v.invalid"}))
        assert await ctx.get_json(URL) == {"ok": 1}
        assert [r.url.path for r in rec.requests] == ["/x", "/y"]

    @pytest.mark.parametrize(
        ("location", "why"),
        [("https://elsewhere.invalid/y", "elsewhere.invalid"), ("http://v.invalid/y", "http://v.invalid")],
    )
    async def test_a_redirect_off_the_listed_https_hosts_is_refused_before_it_is_sent(
        self, location: str, why: str
    ) -> None:
        failed: list[AttemptFailedEvent] = []
        routes = {("GET", "/x"): httpx.Response(302, headers={"Location": location}), ("GET", "/y"): {"ok": 1}}
        ctx, rec = _ctx(routes, redirect_hosts=frozenset({"v.invalid"}), hooks=Hooks(on_attempt_failed=failed.append))
        with pytest.raises(VendorError, match=why) as info:
            await ctx.get_json(URL)
        assert info.value.status == 302 and [r.url.path for r in rec.requests] == ["/x"]  # never retried
        assert [f.error for f in failed] == ["RedirectRefused"]

    async def test_a_redirect_loop_stops_at_the_cap(self) -> None:
        routes = {("GET", "/x"): httpx.Response(302, headers={"Location": "https://v.invalid/x"})}
        ctx, rec = _ctx(routes, redirect_hosts=frozenset({"v.invalid"}))
        with pytest.raises(VendorError, match=f"more than {MAX_REDIRECTS} redirects"):
            await ctx.get_json(URL)
        assert len(rec.requests) == MAX_REDIRECTS + 1

    @pytest.mark.parametrize(
        "exc", [httpx.ConnectError, httpx.ReadTimeout, httpx.TooManyRedirects, httpx.DecodingError]
    )
    async def test_every_request_error_surfaces_as_a_vendor_error(self, exc: type[httpx.RequestError]) -> None:
        def boom(request: httpx.Request) -> httpx.Response:
            raise exc("down", request=request)

        ctx, _ = _ctx({("GET", "/x"): boom}, retry=RetryPolicy(attempts=2, wait_initial=0, wait_jitter=0))
        with pytest.raises(VendorError, match=exc.__name__) as info:
            await ctx.get_json(URL + "?api_key=s3cret")
        assert info.value.status is None and "s3cret" not in str(info.value)


class _Body(httpx.AsyncByteStream):
    """A response stream that records whether it was read and closed."""

    def __init__(self, chunks: int, size: int = 10) -> None:
        self.chunks, self.size = chunks, size
        self.read = self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read = True
        for _ in range(self.chunks):
            yield b"x" * self.size

    async def aclose(self) -> None:
        self.closed = True


class TestBodyCap:
    @staticmethod
    def _serve(body: _Body, headers: dict[str, str] | None = None, status: int = 200) -> Any:
        return lambda _request: httpx.Response(status, headers=headers, stream=body)

    async def test_a_body_at_the_cap_is_read_and_its_connection_released(self) -> None:
        body = _Body(3)
        ctx, _ = _ctx({("GET", "/x"): self._serve(body)}, max_body=30)
        assert (await ctx.request("GET", URL)).content == b"x" * 30
        assert body.closed

    async def test_a_body_over_the_cap_is_refused_never_retried_and_released(self) -> None:
        failed: list[AttemptFailedEvent] = []
        seen: list[int] = []
        body = _Body(4)
        ctx, rec = _ctx(
            {("GET", "/x"): self._serve(body)},
            max_body=30,
            hooks=Hooks(on_attempt_failed=failed.append),
            observe=lambda _ctx, response: seen.append(response.status_code),
        )
        with pytest.raises(VendorError, match=r"40\+ bytes from /x, over the 30 byte cap") as info:
            await ctx.request("GET", URL)
        assert info.value.status == 200 and len(rec.requests) == 1
        assert [(f.attempt, f.error) for f in failed] == [(1, "BodyTooLarge")]
        assert seen == [200] and body.closed  # the observer still sees it; the connection is freed

    async def test_a_compressed_body_is_held_to_the_cap_on_what_it_inflates_to(self) -> None:
        bomb = gzip.compress(b"\0" * 10_000)
        assert len(bomb) < 100
        route = httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=bomb)
        ctx, _ = _ctx({("GET", "/x"): route}, max_body=1_000)
        with pytest.raises(VendorError, match="over the 1000 byte cap"):
            await ctx.request("GET", URL)
        ctx, _ = _ctx({("GET", "/x"): route}, max_body=10_000)
        assert (await ctx.request("GET", URL)).content == b"\0" * 10_000

    async def test_a_declared_length_over_the_cap_is_refused_before_the_body_is_read(self) -> None:
        body = _Body(1)
        ctx, _ = _ctx({("GET", "/x"): self._serve(body, {"Content-Length": "31"})}, max_body=30)
        with pytest.raises(VendorError, match=r"31\+ bytes"):
            await ctx.request("GET", URL)
        assert not body.read and body.closed

    @pytest.mark.parametrize(("method", "status"), [("HEAD", 200), ("GET", 304), ("GET", 204)])
    async def test_a_response_without_a_body_is_not_judged_by_its_declared_length(
        self, method: str, status: int
    ) -> None:
        ctx, _ = _ctx({(method, "/x"): self._serve(_Body(0), {"Content-Length": "999"}, status)}, max_body=30)
        if status == 304:
            with pytest.raises(VendorError, match="HTTP 304"):  # a status, never the cap
                await ctx.request(method, URL)
        else:
            assert (await ctx.request(method, URL)).content == b""

    async def test_a_redirect_body_counts_too(self) -> None:
        routes = {
            ("GET", "/x"): httpx.Response(302, headers={"Location": "https://v.invalid/y"}, content=b"x" * 31),
            ("GET", "/y"): {"ok": 1},
        }
        ctx, rec = _ctx(routes, max_body=30, redirect_hosts=frozenset({"v.invalid"}))
        with pytest.raises(VendorError, match="over the 30 byte cap"):
            await ctx.get_json(URL)
        assert [r.url.path for r in rec.requests] == ["/x"]

    async def test_no_cap_reads_any_body(self) -> None:
        body = _Body(10)
        ctx, _ = _ctx({("GET", "/x"): self._serve(body)}, max_body=None)
        assert len((await ctx.request("GET", URL)).content) == 100
        assert body.closed


class TestThrottle:
    @staticmethod
    def _quota(response: httpx.Response, now: dt.datetime) -> float | None:
        assert now == T0  # the bound clock, not the wall clock
        return 2.5 if response.status_code == 400 and b"Quota Violation" in response.content else None

    async def test_a_quota_refusal_on_a_400_is_rate_limited_and_retried_after_the_vendor_wait(self) -> None:
        failed: list[AttemptFailedEvent] = []
        routes = {("GET", "/x"): [httpx.Response(400, text="Quota Violation"), {"ok": 1}]}
        ctx, rec = _ctx(routes, throttle=self._quota, clock=lambda: T0, hooks=Hooks(on_attempt_failed=failed.append))
        assert await ctx.get_json(URL) == {"ok": 1}
        assert len(rec.requests) == 2 and [(f.status, f.error) for f in failed] == [(400, "RateLimited")]

    async def test_rate_limited_after_the_last_attempt_carries_the_wait(self) -> None:
        ctx, _ = _ctx(
            {("GET", "/x"): httpx.Response(400, text="Quota Violation")},
            throttle=self._quota,
            clock=lambda: T0,
            retry=NO_RETRY,
        )
        with pytest.raises(RateLimited) as info:
            await ctx.get_json(URL)
        assert info.value.status == 400 and info.value.retry_after_s == 2.5

    async def test_an_ordinary_400_and_a_200_are_not_rate_limited(self) -> None:
        ctx, _ = _ctx({("GET", "/x"): httpx.Response(400, text="bad symbol")}, throttle=self._quota, clock=lambda: T0)
        with pytest.raises(VendorError) as info:
            await ctx.get_json(URL)
        assert not isinstance(info.value, RateLimited) and info.value.status == 400
        ctx, _ = _ctx({("GET", "/x"): {"note": "Quota Violation"}}, throttle=self._quota, clock=lambda: T0)
        assert await ctx.get_json(URL) == {"note": "Quota Violation"}

    def test_the_retry_policy_waits_the_vendor_wait_capped(self) -> None:
        p = RetryPolicy(retry_after_max=10)
        assert p.backoff(RateLimited("v", "q", 400, 3.0)) == 3.0
        # 0.0 is a stated wait (the window already reset), not "no wait stated": never the default backoff
        assert p.backoff(RateLimited("v", "q", 400, 0.0)) == 0.0
        assert p.backoff(RateLimited("v", "q", 400, None)) is True
        assert p.backoff(RateLimited("v", "q", 400, 60.0)) == 10.0
        assert p.backoff(RateLimited("v", "q", 400, None)) is True
        assert RetryPolicy(retry_quota_refusals=False).backoff(RateLimited("v", "q", 400, 3.0)) is False
        assert RetryPolicy(retry_statuses=frozenset({503})).backoff(RateLimited("v", "q", 400, 3.0)) == 3.0

    def test_a_quota_report_reaches_the_hooks_and_the_budget(self) -> None:
        seen: list[QuotaEvent] = []

        class Counting:
            async def acquire(self, weight: int = 1) -> float:
                return 0.0

            def observe(self, quota: QuotaEvent) -> None:
                seen.append(quota)
                raise RuntimeError("a raising budget is logged, never fatal")

        ctx, _ = _ctx({}, budget=Counting(), hooks=Hooks(on_quota=seen.append))
        event = QuotaEvent("v", 120, 1, 119, None, "/x")
        ctx.report_quota(event)
        assert seen == [event, event]
        _ctx({})[0].report_quota(event)  # no budget: hooks only


class TestRequestShapeMore:
    async def test_acquire_permit_is_a_no_op_without_a_budget_and_reported_with_one(self) -> None:
        waits: list[LimiterWaitEvent] = []
        ctx, rec = _ctx({}, hooks=Hooks(on_limiter_wait=waits.append))
        await ctx.acquire_permit()
        assert waits == []
        ctx, rec = _ctx(
            {}, budget=LimiterBudget.in_memory([Rate(5, Duration.SECOND)]), hooks=Hooks(on_limiter_wait=waits.append)
        )
        await ctx.acquire_permit()
        assert [w.provider for w in waits] == ["v"] and rec.requests == []


class TestUnbuildableRequest:
    """A request httpx cannot encode is a market-ports `VendorError`, never a bare UnicodeError."""

    TOKEN = "tok-" + chr(0x201C) + "en"  # a curly quote: printable, not ASCII

    async def test_a_header_that_is_not_ascii_is_a_vendor_error_without_the_value(self) -> None:
        failed: list[AttemptFailedEvent] = []
        ctx, rec = _ctx({("GET", "/x"): {"ok": 1}}, hooks=Hooks(on_attempt_failed=failed.append))
        with pytest.raises(
            VendorError, match=re.escape("UnicodeEncodeError: the request to https://v.invalid/x could")
        ) as info:
            await ctx.get_json(URL + "?k=1", headers={"Authorization": f"Bearer {self.TOKEN}"})
        text = repr(info.value) + "".join(traceback.format_exception(info.value))
        assert "tok-" not in text and info.value.__cause__ is None and info.value.__suppress_context__
        assert rec.requests == [] and [(f.status, f.error) for f in failed] == [(None, "UnicodeEncodeError")]

    async def test_a_chain_falls_through_it(self) -> None:
        class Bad(Fetcher[QuotesQuery, Quote]):
            query_model: ClassVar[type[BaseModel]] = QuotesQuery

            async def extract(self, query: QuotesQuery, ctx: FetchContext) -> Any:
                return await ctx.get_json(URL, headers={"X-Key": TestUnbuildableRequest.TOKEN})

            def transform(self, query: QuotesQuery, data: Any, receipt: Receipt) -> list[Quote]:
                return []

        client, _ = replay_client({("GET", "/x"): {"ok": 1}})
        bad = Provider(name="bad", has={Capability.QUOTES: Bad()}).bind(client=client)
        good = TOY.bind(credentials={"token": "x"}, client=replay_client({("GET", "/v0/quotes"): TOY_QUOTES})[0])
        result = await FallbackChain(Capability.QUOTES, [bad, good]).fetch({"symbols": ["ABC"]})
        assert result.provider == "toy" and [f.reason for f in result.failures] == ["vendor"]
