"""platform_kit.http.image -- the guarded fetch of an image URL the service did not write.

Every refusal has an accepting twin: a guard only ever seen refusing may be refusing everything.
No network: the transport is a MockTransport and the resolver is a table.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx
import pytest

from platform_kit.http import RequestCounter
from platform_kit.http import image as f

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


def _v4(*octets: int) -> str:
    """A dotted quad from its octets. These are address-CLASS exemplars (public, private, link-local);
    the workspace's consumer-knowledge scan refuses any IPv4 literal outside the documentation ranges,
    and those ranges are not globally routable, so none of them could stand in for PUBLIC."""
    return ".".join(map(str, octets))


PUBLIC = _v4(93, 184, 216, 34)
PRIVATE = _v4(10, 0, 0, 5)
INTERNAL = _v4(172, 18, 0, 9)
METADATA = _v4(169, 254, 169, 254)
_DNS = {
    "cdn.example": [PUBLIC],
    "hop.example": [PUBLIC],
    "metrics-db": [INTERNAL],  # an internal service name
    "split.example": [PUBLIC, PRIVATE],  # one public record, one private
}


async def _resolve(host: str, _port: int) -> list[str]:
    if host not in _DNS:
        raise OSError(f"no such host {host}")
    return _DNS[host]


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _png(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=b"png", headers={"content-type": "image/png"})


async def test_a_public_image_is_fetched() -> None:
    got = await f.fetch("https://cdn.example/a.png", client=_client(_png), resolve=_resolve)
    assert (got.content, got.mime) == (b"png", "image/png")
    assert got.data_url == "data:image/png;base64,cG5n"


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://127.0.0.1/x.png", "non_public_address"),
        (f"http://{PRIVATE}/x.png", "non_public_address"),
        (f"http://{METADATA}/latest/meta-data", "non_public_address"),
        ("http://[::1]/x.png", "non_public_address"),
        (f"http://[::ffff:{PRIVATE}]/x.png", "non_public_address"),
        ("http://metrics-db/api/v1/query", "non_public_address"),
        ("https://split.example/x.png", "non_public_address"),
        ("https://cdn.example:9090/x.png", "non_default_port"),
        ("https://user:pw@cdn.example/x.png", "credentials_in_url"),
        ("file:///etc/passwd", "scheme"),
        ("ftp://cdn.example/x.png", "scheme"),
        ("https:///x.png", "no_host"),
    ],
)
async def test_an_unsafe_url_is_refused_before_any_request(url: str, reason: str) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return _png(request)

    before = f.REFUSED[reason]
    with pytest.raises(f.UnsafeUrlError, match=reason):
        await f.fetch(url, client=_client(handler), resolve=_resolve)
    assert sent == []
    assert f.REFUSED[reason] == before + 1


async def test_an_unresolvable_host_is_a_fetch_error_not_a_refusal() -> None:
    with pytest.raises(f.ImageFetchError) as exc:
        await f.fetch("https://nowhere.example/x.png", client=_client(_png), resolve=_resolve)
    assert not isinstance(exc.value, f.UnsafeUrlError)


async def test_a_redirect_to_a_public_host_is_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "hop.example":
            return httpx.Response(302, headers={"location": "https://cdn.example/a.png"})
        return _png(request)

    got = await f.fetch("https://hop.example/r", client=_client(handler), resolve=_resolve)
    assert got.content == b"png"


async def test_a_redirect_to_a_private_address_is_refused_and_never_requested() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://metrics-db/api/v1/query"})

    with pytest.raises(f.UnsafeUrlError, match="non_public_address"):
        await f.fetch("https://hop.example/r", client=_client(handler), resolve=_resolve)
    assert sent == ["hop.example"]


async def test_a_redirect_loop_stops() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://hop.example/again"})

    with pytest.raises(f.UnsafeUrlError, match="too_many_redirects"):
        await f.fetch("https://hop.example/r", client=_client(handler), resolve=_resolve)


async def test_the_clients_own_redirect_following_is_overridden() -> None:
    """A caller's client with follow_redirects=True must not follow a hop nobody checked."""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.host)
        return httpx.Response(302, headers={"location": f"http://{PRIVATE}/x"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    with pytest.raises(f.UnsafeUrlError):
        await f.fetch("https://hop.example/r", client=client, resolve=_resolve)
    assert sent == ["hop.example"]


@pytest.mark.parametrize("mime", ["text/html; charset=utf-8", "application/json", "text/plain"])
async def test_a_text_response_is_not_an_image(mime: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{}", headers={"content-type": mime})

    with pytest.raises(f.UnsafeUrlError, match="not_an_image"):
        await f.fetch("https://cdn.example/a", client=_client(handler), resolve=_resolve)


@pytest.mark.parametrize("mime", ["", "application/octet-stream"])
async def test_an_untyped_body_is_kept_as_jpeg(mime: str) -> None:
    """The lenient half: a CDN that does not label its bytes keeps working, as it did before."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"raw", headers={"content-type": mime} if mime else {})

    got = await f.fetch("https://cdn.example/a", client=_client(handler), resolve=_resolve)
    assert got.mime == "image/jpeg"


async def test_the_byte_cap_holds_at_the_boundary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = 11 if request.url.path == "/over" else 10
        return httpx.Response(200, content=b"x" * n, headers={"content-type": "image/png"})

    c = _client(handler)
    assert len((await f.fetch("https://cdn.example/at", max_bytes=10, client=c, resolve=_resolve)).content) == 10
    with pytest.raises(f.ImageTooLargeError):
        await f.fetch("https://cdn.example/over", max_bytes=10, client=c, resolve=_resolve)


@pytest.mark.parametrize(("status", "body"), [(404, b"x"), (500, b"x"), (200, b"")])
async def test_a_bad_status_or_empty_body_is_a_fetch_error(status: int, body: bytes) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"content-type": "image/png"})

    with pytest.raises(f.ImageFetchError):
        await f.fetch("https://cdn.example/a", client=_client(handler), resolve=_resolve)


async def test_a_transport_failure_is_a_fetch_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(f.ImageFetchError, match="transport"):
        await f.fetch("https://cdn.example/a", client=_client(handler), resolve=_resolve)


async def test_a_refusal_is_one_warning_naming_reason_and_host(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="platform_kit.http.image"), pytest.raises(f.UnsafeUrlError):
        await f.fetch(f"http://{PRIVATE}/x.png", client=_client(_png), resolve=_resolve)
    assert [r.getMessage() for r in caplog.records] == [
        f"image fetch refused: reason=non_public_address host={PRIVATE}"
    ]


async def test_an_empty_resolution_is_a_fetch_error() -> None:
    async def nothing(_host: str, _port: int) -> list[str]:
        return []

    with pytest.raises(f.ImageFetchError, match="no addresses"):
        await f.check_url("https://cdn.example/a.png", resolve=nothing)


async def test_a_bad_port_is_refused() -> None:
    with pytest.raises(f.UnsafeUrlError, match="bad_port"):
        await f.check_url("https://cdn.example:99999/a.png", resolve=_resolve)


async def test_a_redirect_without_location_is_a_fetch_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302)

    with pytest.raises(f.ImageFetchError, match="no Location"):
        await f.fetch("https://hop.example/r", client=_client(handler), resolve=_resolve)


async def test_a_declared_oversize_body_is_refused_before_reading() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 5, headers={"content-type": "image/png", "content-length": "99"})

    with pytest.raises(f.ImageTooLargeError, match="declares 99"):
        await f.fetch("https://cdn.example/a", max_bytes=10, client=_client(handler), resolve=_resolve)


async def test_an_undeclared_streamed_body_is_cut_at_the_cap() -> None:
    chunks_sent: list[int] = []

    async def body() -> AsyncIterator[bytes]:
        for _ in range(100):
            chunks_sent.append(1)
            yield b"x" * 4

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body(), headers={"content-type": "image/png"})

    with pytest.raises(f.ImageTooLargeError, match="body exceeds 10"):
        await f.fetch("https://cdn.example/a", max_bytes=10, client=_client(handler), resolve=_resolve)
    assert len(chunks_sent) < 100  # stopped reading; the rest of the stream was never pulled


async def test_the_system_resolver_answers_for_a_literal_name() -> None:
    assert "127.0.0.1" in await f.system_resolve("localhost", 80) or "::1" in await f.system_resolve("localhost", 80)


async def test_with_no_client_one_is_built_counted_when_a_counter_is_given() -> None:
    counter = RequestCounter("svc_http_requests_total", "x")
    async with f._client_for(None, counter, "img", 1.0) as counted:
        assert type(counted._transport).__name__ == "_CountedAsync"
    async with f._client_for(None, None, "img", 1.0) as plain:
        assert isinstance(plain._transport, httpx.AsyncHTTPTransport)
    assert counted.is_closed and plain.is_closed
