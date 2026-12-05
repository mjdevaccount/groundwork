"""research.adapters on mock transports, and the ports they bind to.

crawl4ai (the JS tier), web_page (the SSRF-guarded fallback), reach (the /readyz probe), searxng
and yahoo_chart. Name resolution is faked at `socket.getaddrinfo`, so no test touches DNS or the
network. Every client counts on the consumer's `RequestCounter` under its own fixed label.
"""

from __future__ import annotations

import socket
from typing import Any
from unittest import mock

import httpx
import pytest

from content_data.research.adapters import web_page
from content_data.research.adapters.crawl4ai import MIN_CHARS, Crawl4ai
from content_data.research.adapters.reach import Reach
from content_data.research.adapters.searxng import Searx
from content_data.research.adapters.web_page import (
    FetchRefused,
    UserAgents,
    WebPage,
    html_to_text,
    is_internal_host,
)
from content_data.research.adapters.yahoo_chart import YahooChart
from content_data.research.repositories.fetch_cache_repo import FetchCacheRepo
from content_data.research.repositories.ledger_repo import LedgerRepo
from content_data.research.usecases import ports
from platform_kit.http import RequestCounter

ARTICLE = "<html><script>x()</script><nav>menu</nav><p>The Fed held rates.</p><p>Second para.</p></html>"

ADDRS = {
    "public.example": "2606:4700:4700::1111",
    "lan.example": "fd00::10",
    "meta.example": "fe80::a9fe:a9fe",
    "loop.example": "127.0.0.1",
    "v6loop.example": "::1",
    "scoped.example": "fe80::1%eth0",
    "garbage.example": "not-an-ip",
}


@pytest.fixture
def counter() -> RequestCounter:
    return RequestCounter("test_http_requests_total", "test")


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def getaddrinfo(host: str, *_a: Any, **_k: Any) -> list[tuple[Any, ...]]:
        if host not in ADDRS:
            raise socket.gaierror("unresolvable")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ADDRS[host], 0))]

    monkeypatch.setattr(
        web_page.socket, "getaddrinfo", mock.create_autospec(socket.getaddrinfo, side_effect=getaddrinfo)
    )
    monkeypatch.setattr(web_page, "_verdicts", {})


def _mock(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


class TestSsrfGuard:
    @pytest.mark.parametrize(
        ("host", "internal"),
        [
            ("public.example", False),
            ("lan.example", True),
            ("meta.example", True),
            ("loop.example", True),
            ("v6loop.example", True),
            ("scoped.example", True),
            ("garbage.example", True),
            ("nosuch.example", True),
            ("", True),
            (None, True),
            ("PUBLIC.example.", False),
        ],
    )
    def test_only_a_public_address_passes(self, host: str | None, internal: bool) -> None:
        assert is_internal_host(host) is internal

    def test_a_verdict_is_cached(self) -> None:
        assert is_internal_host("public.example") is False
        assert web_page.socket.getaddrinfo.call_count == 1
        assert is_internal_host("public.example") is False
        assert web_page.socket.getaddrinfo.call_count == 1

    def test_a_redirect_into_the_lan_is_refused_at_the_hop(self, counter: RequestCounter) -> None:
        seen: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.host)
            return httpx.Response(302, headers={"location": "http://meta.example/latest/meta-data/"})

        with pytest.raises(FetchRefused):
            WebPage(counter=counter, inner=_mock(handler)).fetch_text("https://public.example/a")
        assert seen == ["public.example"]  # the internal target was never requested

    def test_a_public_redirect_is_followed_and_cleaned(self, counter: RequestCounter) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/a":
                return httpx.Response(301, headers={"location": "/b"})
            return httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html; charset=utf-8"})

        text = WebPage(counter=counter, inner=_mock(handler)).fetch_text("https://public.example/a")
        assert "The Fed held rates." in text
        assert "x()" not in text
        assert "menu" not in text
        assert counter.snapshot() == {("research_web", "3xx"): 1, ("research_web", "2xx"): 1}

    def test_the_read_is_capped(self, counter: RequestCounter, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(web_page, "READ_CAP", 10)
        page = WebPage(counter=counter, inner=_mock(lambda req: httpx.Response(200, text="abcdefghij" * 50)))
        assert page.fetch_text("https://public.example/a") == "abcdefghij"

    def test_a_redirect_loop_gives_up(self, counter: RequestCounter) -> None:
        loop = _mock(lambda req: httpx.Response(302, headers={"location": "/again"}))
        with pytest.raises(httpx.TooManyRedirects):
            WebPage(counter=counter, inner=loop).fetch_text("https://public.example/a")

    def test_an_http_error_raises(self, counter: RequestCounter) -> None:
        with pytest.raises(httpx.HTTPStatusError):
            WebPage(counter=counter, inner=_mock(lambda req: httpx.Response(403))).fetch_text(
                "https://public.example/a"
            )


def test_user_agents_per_host_family_and_html_strip(counter: RequestCounter) -> None:
    agents = UserAgents(sec_contact="ops@vendor.example", reddit="web:reader:v1 (by someone)")
    assert agents.for_url("https://www.sec.gov/x") == "ops@vendor.example personal research"
    assert UserAgents().for_url("https://www.sec.gov/x") == "personal research"
    assert UserAgents(sec_fallback="fallback").for_url("https://www.sec.gov/x") == "fallback"
    assert agents.for_url("https://old.reddit.com/r/x") == "web:reader:v1 (by someone)"
    assert agents.for_url("https://news.example/x") == "Mozilla/5.0"
    assert agents.for_url("https://sec.gov/x") == "ops@vendor.example personal research"
    assert agents.for_url("https://evilsec.gov/x") == "Mozilla/5.0"  # a lookalike suffix is not the domain
    assert agents.for_url("https://notreddit.com/x") == "Mozilla/5.0"
    assert [ln.strip() for ln in html_to_text("<div>a</div><div>b</div>").splitlines()] == ["a", "b"]

    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers["user-agent"])
        return httpx.Response(200, text="<p>x</p>")

    WebPage(agents, counter=counter, inner=_mock(handler)).fetch_text("https://www.sec.gov/x")
    assert seen == ["ops@vendor.example personal research"]


class TestCrawl4ai:
    def test_posts_fit_with_the_bearer_and_returns_markdown(self, counter: RequestCounter) -> None:
        seen: dict[str, Any] = {}

        def handler(req: httpx.Request) -> httpx.Response:
            seen.update(auth=req.headers.get("authorization"), body=req.content)
            return httpx.Response(200, json={"markdown": "word " * MIN_CHARS})

        out = Crawl4ai("http://c4/md", "tok", counter=counter, inner=_mock(handler)).fetch("https://public.example/a")
        assert out is not None
        assert out.startswith("word")
        assert seen["auth"] == "Bearer tok"
        assert b'"f":"fit"' in seen["body"].replace(b" ", b"")
        assert counter.snapshot() == {("crawl4ai", "2xx"): 1}

    def test_no_token_sends_no_bearer(self, counter: RequestCounter) -> None:
        seen: list[str | None] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req.headers.get("authorization"))
            return httpx.Response(200, json={"markdown": "word " * MIN_CHARS})

        Crawl4ai("http://c4/md", counter=counter, inner=_mock(handler)).fetch("https://public.example/a")
        assert seen == [None]

    @pytest.mark.parametrize(
        "response",
        [
            httpx.Response(200, json={"markdown": "too thin"}),
            httpx.Response(500),
            httpx.Response(200, text="not json"),
        ],
    )
    def test_thin_or_failed_falls_back(self, response: httpx.Response, counter: RequestCounter) -> None:
        c4 = Crawl4ai("http://c4/md", counter=counter, inner=_mock(lambda req: response))
        assert c4.fetch("https://public.example/a") is None


def test_reach_counts_any_status_as_up_and_a_transport_error_as_down(counter: RequestCounter) -> None:
    assert Reach(counter=counter, inner=_mock(lambda req: httpx.Response(405)))("http://c4/md") == {
        "up": True,
        "status": 405,
    }

    def refuse(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert Reach(counter=counter, inner=_mock(refuse))("http://llama/v1/models") == {
        "up": False,
        "error": "ConnectError",
    }


class TestSearx:
    def test_search_sends_the_resolved_lane_and_the_loopback_forward(self, counter: RequestCounter) -> None:
        seen: list[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={"results": []})

        sx = Searx("http://searx.test/search", counter=counter, inner=_mock(handler))
        assert sx.search("fed", recency="week", category="news", engines=["a", "b"]) == {"results": []}
        q = dict(seen[0].url.params)
        assert q == {"q": "fed", "format": "json", "time_range": "week", "categories": "news", "engines": "a,b"}
        assert seen[0].headers["x-forwarded-for"] == "127.0.0.1"
        assert counter.snapshot() == {("searxng", "2xx"): 1}

    def test_a_bare_search_sends_only_the_query(self, counter: RequestCounter) -> None:
        seen: list[httpx.Request] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={})

        Searx("http://searx.test/search", counter=counter, inner=_mock(handler)).search("fed")
        assert dict(seen[0].url.params) == {"q": "fed", "format": "json"}

    @pytest.mark.parametrize(
        ("response", "exc"),
        [(httpx.Response(502), httpx.HTTPStatusError), (httpx.Response(200, json=[1]), ValueError)],
    )
    def test_a_failure_raises_for_the_ledger(
        self, response: httpx.Response, exc: type[Exception], counter: RequestCounter
    ) -> None:
        with pytest.raises(exc):
            Searx("http://searx.test/search", counter=counter, inner=_mock(lambda req: response)).search("q")

    def test_the_registry_is_read_cached_and_kept_on_failure(self, counter: RequestCounter) -> None:
        calls: list[str] = []
        ok = {"value": True}

        def handler(req: httpx.Request) -> httpx.Response:
            calls.append(req.url.path)
            if not ok["value"]:
                return httpx.Response(500)
            return httpx.Response(
                200,
                json={"categories": ["general", "news"], "engines": [{"name": "ddg", "enabled": True}]},
            )

        sx = Searx("http://searx.test/search", counter=counter, inner=_mock(handler))
        first = sx.registry(now=1000.0)
        assert first is not None
        assert calls == ["/config"]
        assert sx.registry(now=1001.0) is first  # cached inside TTL
        ok["value"] = False
        assert sx.registry(now=10_000_000.0) is first  # a failed re-read keeps the last good value
        assert calls == ["/config", "/config"]

    def test_a_never_read_registry_is_none(self, counter: RequestCounter) -> None:
        sx = Searx("http://searx.test/search", counter=counter, inner=_mock(lambda req: httpx.Response(500)))
        assert sx.registry() is None


class TestYahooChart:
    def test_meta_is_the_first_results_meta_and_the_symbol_is_quoted(self, counter: RequestCounter) -> None:
        seen: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(str(req.url))
            return httpx.Response(200, json={"chart": {"result": [{"meta": {"regularMarketPrice": 5.5}}]}})

        assert YahooChart(counter=counter, inner=_mock(handler)).meta("^VIX") == {"regularMarketPrice": 5.5}
        assert "/v8/finance/chart/%5EVIX?" in seen[0]
        assert counter.snapshot() == {("yahoo_chart", "2xx"): 1}

    def test_a_bad_status_raises(self, counter: RequestCounter) -> None:
        with pytest.raises(httpx.HTTPStatusError):
            YahooChart(counter=counter, inner=_mock(lambda req: httpx.Response(404))).meta("NOPE")

    def test_a_meta_that_is_not_an_object_raises(self, counter: RequestCounter) -> None:
        body = {"chart": {"result": [{"meta": None}]}}
        with pytest.raises(ValueError, match="not an object"):
            YahooChart(counter=counter, inner=_mock(lambda req: httpx.Response(200, json=body))).meta("XYZ")


def test_the_adapters_satisfy_the_usecase_ports(tmp_path: Any, counter: RequestCounter) -> None:
    """What a composition root binds must be what the usecases were written against."""
    assert isinstance(Searx("http://searx.test/search", counter=counter), ports.SearchProvider)
    assert isinstance(Crawl4ai("http://c4/md", counter=counter), ports.Renderer)
    assert isinstance(WebPage(counter=counter), ports.PlainFetch)
    assert isinstance(FetchCacheRepo(str(tmp_path / "fc.db")), ports.PageCache)
    assert isinstance(LedgerRepo(str(tmp_path / "l.db")), ports.Ledger)
