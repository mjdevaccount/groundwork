"""Fetch an image whose URL the service did not write: address-class refusal and a byte cap.

An image URL that arrives inside third-party content is chosen by whoever wrote that content, and
the fetch runs from inside the service's own network, next to its database and internal APIs. A
plain `httpx.get(url)` asks nothing about where the URL points, follows redirects blind, and reads
whatever size the far end sends.

The rule is about the ADDRESS CLASS, not a host list: every address the name resolves to must be
globally routable (`ipaddress` `is_global`, an IPv4-mapped IPv6 judged as its IPv4). That refuses
loopback, private, link-local and internal service names by construction, and cannot drop a
legitimate public host nobody thought to list.

  scheme     http / https only, on the scheme's own port, no credentials in the URL
  address    every resolved address must be global
  redirects  followed HERE, one hop at a time, each hop re-checked (httpx would not ask)
  body       streamed under a byte cap; a text / JSON / XML response is not an image
  refusals   one WARNING on this module's logger with host + reason, counted in `REFUSED`

KNOWN RESIDUAL: the name is resolved here and again by the HTTP client, so a record that changes
between the two lookups is not caught. Closing it means dialling the checked address directly
(a connection-level guard); the ones published today refuse a custom transport, which is how a
counted client is built (`platform_kit.http`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import logging
import socket
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin, urlsplit

import httpx

from platform_kit.http import RequestCounter, async_client
from platform_kit.textfile import escape_label

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = [
    "MAX_BYTES",
    "REFUSED",
    "FetchedImage",
    "ImageFetchError",
    "ImageTooLargeError",
    "Resolver",
    "UnsafeUrlError",
    "check_url",
    "fetch",
    "refused_lines",
    "system_resolve",
]

log: logging.Logger = logging.getLogger(__name__)

#: The default body cap, in bytes.
MAX_BYTES: Final = 12_000_000
_TIMEOUT_S = 30.0
_MAX_REDIRECTS = 3
_DEFAULT_PORT = {"http": 80, "https": 443}
_NOT_AN_IMAGE = ("text/", "application/json", "application/xml", "application/xhtml")
_FALLBACK_MIME = "image/jpeg"

#: `(host, port) -> addresses`; the default asks the system resolver.
Resolver = Callable[[str, int], Awaitable[list[str]]]

#: {reason: refusals since this process started}
REFUSED: Counter[str] = Counter()


def refused_lines(metric: str, help_text: str = "Image URLs the guarded fetch refused, by reason.") -> list[str]:
    """`REFUSED` as Prometheus text-exposition lines (no trailing newline), one `{reason=...}`
    series per reason; EMPTY until a URL is refused (absent is honest: a zero would claim the fetch
    was exercised). The metric name is the caller's; it must end `_total`.
    """
    if not metric.endswith("_total"):
        raise ValueError(f"{metric}: a counter's name must end '_total'")
    counts = dict(REFUSED)
    if not counts:
        return []
    out = [f"# HELP {metric} {help_text}", f"# TYPE {metric} counter"]
    out.extend(f'{metric}{{reason="{escape_label(r)}"}} {n}' for r, n in sorted(counts.items()))
    return out


class ImageFetchError(Exception):
    """The image could not be fetched (transport, status, empty body, unresolvable host)."""


class UnsafeUrlError(ImageFetchError):
    """The URL, or a hop it redirected to, points somewhere the service must not fetch from.
    Retrying cannot change the answer."""


class ImageTooLargeError(ImageFetchError):
    """The body exceeds the byte cap. Retrying cannot change the answer."""


@dataclass(frozen=True, slots=True)
class FetchedImage:
    """The bytes and the MIME type they were served as (`image/jpeg` when the server named none)."""

    content: bytes
    mime: str

    @property
    def b64(self) -> str:
        return base64.b64encode(self.content).decode("ascii")

    @property
    def data_url(self) -> str:
        return f"data:{self.mime};base64,{self.b64}"


async def system_resolve(host: str, port: int) -> list[str]:
    """Every address the system resolver returns for `host`, sorted and de-duplicated."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _refuse(reason: str, host: str) -> UnsafeUrlError:
    REFUSED[reason] += 1
    log.warning("image fetch refused: reason=%s host=%s", reason, host[:120])
    return UnsafeUrlError(f"refused ({reason}): {host[:120]}")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # strip an IPv6 zone id
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_global)


async def check_url(url: str, *, resolve: Resolver = system_resolve) -> None:
    """Raise `UnsafeUrlError` unless `url` is a plain web URL whose host is globally routable."""
    parts = urlsplit((url or "").strip())
    host = parts.hostname or ""
    if parts.scheme not in _DEFAULT_PORT:
        raise _refuse("scheme", host or url[:60])
    if not host:
        raise _refuse("no_host", url[:60])
    if parts.username is not None or parts.password is not None:
        raise _refuse("credentials_in_url", host)
    try:
        port = parts.port or _DEFAULT_PORT[parts.scheme]
    except ValueError as exc:
        raise _refuse("bad_port", host) from exc
    if port != _DEFAULT_PORT[parts.scheme]:
        raise _refuse("non_default_port", host)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolve(host, port)
        except OSError as exc:
            raise ImageFetchError(f"cannot resolve {host[:120]}: {exc}") from exc
    if not addresses:
        raise ImageFetchError(f"cannot resolve {host[:120]}: no addresses")
    if not all(_is_public(a) for a in addresses):
        raise _refuse("non_public_address", host)


@contextlib.asynccontextmanager
async def _client_for(
    client: httpx.AsyncClient | None, counter: RequestCounter | None, label: str, timeout_s: float
) -> AsyncIterator[httpx.AsyncClient]:
    if client is not None:
        yield client
        return
    own = (
        async_client(label=label, counter=counter, timeout_s=timeout_s)
        if counter is not None
        else httpx.AsyncClient(timeout=timeout_s)
    )
    async with own:
        yield own


async def _read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise ImageTooLargeError(f"declares {declared} bytes (cap {max_bytes})")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > max_bytes:
            raise ImageTooLargeError(f"body exceeds {max_bytes} bytes")
    if not body:
        raise ImageFetchError("empty body")
    return bytes(body)


async def fetch(
    url: str,
    *,
    max_bytes: int = MAX_BYTES,
    timeout_s: float = _TIMEOUT_S,
    client: httpx.AsyncClient | None = None,
    counter: RequestCounter | None = None,
    label: str = "image_fetch",
    resolve: Resolver | None = None,
) -> FetchedImage:
    """GET one image. Raises `ImageFetchError`; its two subclasses mark the failures a retry cannot fix.

    With no `client`, one is built for the call: counted on `label` into `counter` when one is
    given (`platform_kit.http.async_client`), a plain client otherwise. A passed client must not
    follow redirects on its own; each hop is followed and re-checked here.
    """
    resolve = resolve or system_resolve
    target = (url or "").strip()
    async with _client_for(client, counter, label, timeout_s) as c:
        for _hop in range(_MAX_REDIRECTS + 1):
            await check_url(target, resolve=resolve)
            try:
                async with c.stream("GET", target, follow_redirects=False) as r:
                    if r.is_redirect:
                        location = r.headers.get("location", "")
                        if not location:
                            raise ImageFetchError(f"HTTP {r.status_code} with no Location")
                        target = urljoin(target, location)
                        continue
                    if r.status_code != 200:
                        raise ImageFetchError(f"HTTP {r.status_code} for {target[:120]}")
                    mime = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if mime.startswith(_NOT_AN_IMAGE):
                        raise _refuse("not_an_image", urlsplit(target).hostname or "")
                    content = await _read_capped(r, max_bytes)
            except httpx.HTTPError as exc:
                raise ImageFetchError(f"transport: {type(exc).__name__}: {exc}") from exc
            return FetchedImage(content, mime if mime.startswith("image/") else _FALLBACK_MIME)
    raise _refuse("too_many_redirects", urlsplit(target).hostname or "")
