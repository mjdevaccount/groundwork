"""The ONE HTTP path to a Windmill server, shared by the reader (`client`) and the writer (`write`).

Stdlib only (`urllib`). A request carries the token from `token_source`, read on EVERY call (a
rotated token is picked up without a restart), and it never appears in an error. A redirect is
answered, never followed, so the token never reaches another host. Every failure is one named
`EngineBlind` reason: `unreachable` (no answer), `auth` (401/403, or an empty token), `not_found`
(404), `http` (any other non-2xx, after `retries` on a status in `RETRY_STATUSES`), `bad_response`
(not HTTP at all).
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from ..jobs import EngineBlind

__all__ = [
    "RETRY_STATUSES",
    "Endpoint",
    "Sender",
    "Transport",
    "request",
    "urllib_send",
    "urllib_transport",
]

#: statuses a new attempt can clear: rate limited, or a proxy in front of a restarting server
RETRY_STATUSES = frozenset({429, 502, 503, 504})

#: (url, headers, timeout_s) -> (status, body): one GET. Raises OSError when there is no answer at
#: all, `http.client.HTTPException` when the answer is not HTTP.
Transport = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]

#: (method, url, headers, body, timeout_s) -> (status, body): one request with a body. Raises as
#: `Transport` does.
Sender = Callable[[str, str, Mapping[str, str], bytes, float], tuple[int, bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx is answered, never followed: urllib would resend `Authorization` to wherever it
    points (another host, or https -> http), and a login page's 200 would read as an answer."""

    def redirect_request(self, *_args: object, **_kw: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _open(req: urllib.request.Request, timeout_s: float) -> tuple[int, bytes]:
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            return int(resp.status), bytes(resp.read())
    except urllib.error.HTTPError as e:
        with e:
            return int(e.code), bytes(e.read())


def urllib_transport(url: str, headers: Mapping[str, str], timeout_s: float) -> tuple[int, bytes]:
    """The default reader transport: one GET through `urllib`; a non-2xx answer (a 3xx included) is
    returned, not raised, and no redirect is followed."""
    return _open(urllib.request.Request(url, headers=dict(headers), method="GET"), timeout_s)


def urllib_send(method: str, url: str, headers: Mapping[str, str], body: bytes, timeout_s: float) -> tuple[int, bytes]:
    """The default writer transport: one request with a body through `urllib`, answered the way
    `urllib_transport` answers."""
    return _open(urllib.request.Request(url, data=body, headers=dict(headers), method=method), timeout_s)


@dataclass(frozen=True)
class Endpoint:
    """One Windmill workspace and how to reach it. The ONE constructor check the reader and the
    writer share: an http(s) URL with a host, a named workspace, `retries >= 0` and `timeout_s > 0`,
    else `ValueError`. `api` is `<base>/api`, `ws` is `<base>/api/w/<workspace>`."""

    base_url: str
    workspace: str
    token_source: Callable[[], str]
    timeout_s: float
    retries: int
    backoff_s: float
    sleep: Callable[[float], None]

    def __post_init__(self) -> None:
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"base_url {self.base_url!r} must be an http(s) URL with a host")
        if not self.workspace:
            raise ValueError("workspace must be named")
        if self.retries < 0 or self.timeout_s <= 0:
            raise ValueError("retries must be >= 0 and timeout_s > 0")

    @property
    def api(self) -> str:
        return self.base_url.rstrip("/") + "/api"

    @property
    def ws(self) -> str:
        return f"{self.api}/w/{quote(self.workspace, safe='')}"

    def call(
        self, do: Callable[[Mapping[str, str]], tuple[int, bytes]], headers: Mapping[str, str] | None = None
    ) -> bytes:
        """`request(do)` with this endpoint's token, retries and backoff."""
        return request(
            do,
            token_source=self.token_source,
            retries=self.retries,
            backoff_s=self.backoff_s,
            sleep=self.sleep,
            headers=headers,
        )


def request(
    do: Callable[[Mapping[str, str]], tuple[int, bytes]],
    *,
    token_source: Callable[[], str],
    retries: int,
    backoff_s: float,
    sleep: Callable[[float], None],
    headers: Mapping[str, str] | None = None,
) -> bytes:
    """Run `do(headers)` with the bearer token until a 2xx body, a final refusal, or no answer.
    Only a status in `RETRY_STATUSES` is retried, `retries` times, backing off `backoff_s * 2**n`."""
    token = token_source()
    if not token:
        raise EngineBlind("auth", "the token source returned an empty token")
    sent = {"Authorization": f"Bearer {token}", "Accept": "application/json", **(headers or {})}
    for attempt in range(retries + 1):
        try:
            status, body = do(sent)
        except OSError as e:  # URLError, a refused connection and a timeout are all OSError
            raise EngineBlind("unreachable", type(e).__name__) from e
        except http.client.HTTPException as e:  # a bad status line, a body cut short
            raise EngineBlind("bad_response", type(e).__name__) from e
        if 200 <= status < 300:
            return body
        if status in RETRY_STATUSES and attempt < retries:
            sleep(backoff_s * 2**attempt)
            continue
        if status in (401, 403):
            raise EngineBlind("auth", status=status)
        raise EngineBlind("not_found" if status == 404 else "http", status=status)
    raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises
