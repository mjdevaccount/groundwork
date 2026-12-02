"""platform_kit.http: every request counted per (client, outcome), the bearer built once."""

from __future__ import annotations

import threading

import httpx
import pytest

from platform_kit import http

METRIC = "svc_http_requests_total"


@pytest.fixture
def counter() -> http.RequestCounter:
    return http.RequestCounter(METRIC, "Outbound requests\n  by client and outcome.")


def _status(code: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _req: httpx.Response(code, json={"ok": code < 400}))


def _refused(_req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused")


async def test_async_client_counts_each_outcome_under_its_label(counter: http.RequestCounter) -> None:
    async with http.async_client(label="a", counter=counter, timeout_s=1, inner=_status(200)) as c:
        await c.get("http://x/a")
        await c.get("http://x/b")
    async with http.async_client(label="a", counter=counter, timeout_s=1, inner=_status(503)) as c:
        await c.get("http://x/c")
    async with http.async_client(label="a", counter=counter, timeout_s=1, inner=httpx.MockTransport(_refused)) as c:
        with pytest.raises(httpx.ConnectError):
            await c.get("http://x/d")
    assert counter.snapshot() == {("a", "2xx"): 2, ("a", "5xx"): 1, ("a", "error"): 1}


def test_sync_client_counts_too(counter: http.RequestCounter) -> None:
    with http.sync_client(label="s", counter=counter, timeout_s=1, inner=_status(404)) as c:
        assert c.get("http://x/a").status_code == 404
    with (
        http.sync_client(label="s", counter=counter, timeout_s=1, inner=httpx.MockTransport(_refused)) as c,
        pytest.raises(httpx.ConnectError),
    ):
        c.get("http://x/b")
    assert counter.snapshot() == {("s", "4xx"): 1, ("s", "error"): 1}


async def test_a_counted_transport_goes_into_a_client_someone_else_builds(counter: http.RequestCounter) -> None:
    async with httpx.AsyncClient(transport=http.counted_transport("t", counter, _status(302))) as c:
        await c.get("http://x/a")
    with httpx.Client(transport=http.counted_sync_transport("t", counter, _status(204))) as s:
        s.get("http://x/b")
    assert counter.snapshot() == {("t", "3xx"): 1, ("t", "2xx"): 1}


def test_default_inner_transports_are_the_real_ones(counter: http.RequestCounter) -> None:
    assert isinstance(http.counted_transport("t", counter)._inner, httpx.AsyncHTTPTransport)  # type: ignore[attr-defined]
    assert isinstance(http.counted_sync_transport("t", counter)._inner, httpx.HTTPTransport)  # type: ignore[attr-defined]


def test_render_is_absent_until_a_request_then_one_series_per_label_outcome(counter: http.RequestCounter) -> None:
    assert counter.render_lines() == []  # absent is honest; 0 would claim the client was exercised
    counter.count("cf", "2xx")
    counter.count("cf", "2xx")
    counter.count('we"ird', "5xx")
    assert counter.render_lines() == [
        f"# HELP {METRIC} Outbound requests by client and outcome.",
        f"# TYPE {METRIC} counter",
        f'{METRIC}{{client="cf",outcome="2xx"}} 2',
        f'{METRIC}{{client="we\\"ird",outcome="5xx"}} 1',
    ]
    counter.reset()
    assert counter.render_lines() == []


def test_an_outcome_outside_the_enum_is_refused(counter: http.RequestCounter) -> None:
    with pytest.raises(ValueError, match="teapot"):
        counter.count("cf", "teapot")
    assert counter.snapshot() == {}


@pytest.mark.parametrize("bad", ["", "9lives", "has space", "dash-ed"])
def test_the_metric_name_is_required_and_valid(bad: str) -> None:
    with pytest.raises(ValueError, match="metric name"):
        http.RequestCounter(bad, "x")


def test_counting_is_thread_safe(counter: http.RequestCounter) -> None:
    def hammer() -> None:
        for _ in range(500):
            counter.count("t", "2xx")

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert counter.snapshot() == {("t", "2xx"): 4000}


@pytest.mark.parametrize(("status", "want"), [(100, "2xx"), (200, "2xx"), (301, "3xx"), (404, "4xx"), (599, "5xx")])
def test_outcome(status: int, want: str) -> None:
    assert http.outcome(status) == want


@pytest.mark.parametrize(
    ("token", "want"),
    [
        ("abc", {"Authorization": "Bearer abc"}),
        ("  abc \n", {"Authorization": "Bearer abc"}),
        ("", {}),
        (None, {}),
        ("   ", {}),
    ],
)
def test_bearer(token: str | None, want: dict[str, str]) -> None:
    assert http.bearer(token) == want
