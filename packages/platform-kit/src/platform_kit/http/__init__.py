"""The one outbound-HTTP client builder: every request counted per (client, outcome).

A service that builds its HTTP clients in many places, each with its own timeout literal and
`Authorization` f-string, sees a dead token, a 401 or an upstream answering 5xx only as each
caller's fallback value (`None`, `[]`, "unknown"): computed and returned, never counted anywhere a
rule could read. Build every client here and each request lands in a `RequestCounter`, one series
per (client label, outcome), rendered as Prometheus text lines into the service's own exposition.

- `RequestCounter(metric, help)`: the counter. The metric name is REQUIRED: it is the consumer's
  series, and a library default would collide across services on one Prometheus. A client that
  made no request publishes nothing; absent is honest, a zero would claim it was exercised.
- `async_client` / `sync_client`: an `httpx` client whose transport counts. `inner=` takes an
  `httpx.MockTransport` in tests. Passing a transport turns off httpx's environment proxy mounts.
- `counted_transport` / `counted_sync_transport`: the counting transport alone, for a client
  someone else builds.
- `bearer(token)`: the header, `{}` for an empty token (a literal "Bearer " is a malformed one).

Outcomes are `2xx`, `3xx`, `4xx`, `5xx` and `error` (no response: connect, timeout, protocol).
`platform_kit.http.image` is the guarded fetch of a URL the service did not write.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Final

import httpx

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "OUTCOMES",
    "RequestCounter",
    "async_client",
    "bearer",
    "counted_sync_transport",
    "counted_transport",
    "outcome",
    "sync_client",
]

#: Every outcome label a request can end as; `error` = no response at all.
OUTCOMES: Final = ("2xx", "3xx", "4xx", "5xx", "error")


def outcome(status: int) -> str:
    """The outcome label for an HTTP status (1xx never reaches a caller; folded into 2xx)."""
    if status >= 500:
        return "5xx"
    if status >= 400:
        return "4xx"
    if status >= 300:
        return "3xx"
    return "2xx"


class RequestCounter:
    """Requests per (client label, outcome), monotonic for the life of the process. Thread-safe."""

    def __init__(self, metric: str, help: str) -> None:  # noqa: A002 -- the exposition's own word
        if not metric or not metric.replace("_", "").replace(":", "").isalnum() or metric[0].isdigit():
            raise ValueError(f"not a Prometheus metric name: {metric!r}")
        self.metric = metric
        self.help = " ".join(help.split())
        self._lock = threading.Lock()  # a sync client runs in worker threads too
        self._counts: dict[tuple[str, str], int] = {}

    def count(self, client: str, result: str) -> None:
        """One request on `client` ended as `result`. A label outside `OUTCOMES` raises: it would be
        a series nobody alerts on."""
        if result not in OUTCOMES:
            raise ValueError(f"http outcome {result!r} not in {OUTCOMES}")
        with self._lock:
            self._counts[(client, result)] = self._counts.get((client, result), 0) + 1

    def snapshot(self) -> dict[tuple[str, str], int]:
        """A copy of the counts, keyed (client, outcome)."""
        with self._lock:
            return dict(self._counts)

    def render_lines(self) -> list[str]:
        """Prometheus text-exposition lines (no trailing newline); empty until a request is made."""
        counts = self.snapshot()
        if not counts:
            return []
        out = [f"# HELP {self.metric} {self.help}", f"# TYPE {self.metric} counter"]
        out.extend(
            f'{self.metric}{{client="{_label(client)}",outcome="{result}"}} {n}'
            for (client, result), n in sorted(counts.items())
        )
        return out

    def reset(self) -> None:
        """Forget every count (tests)."""
        with self._lock:
            self._counts.clear()


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _CountedAsync(httpx.AsyncBaseTransport):
    def __init__(self, label: str, counter: RequestCounter, inner: httpx.AsyncBaseTransport) -> None:
        self._label, self._counter, self._inner = label, counter, inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            resp = await self._inner.handle_async_request(request)
        except Exception:
            self._counter.count(self._label, "error")
            raise
        self._counter.count(self._label, outcome(resp.status_code))
        return resp

    async def aclose(self) -> None:
        await self._inner.aclose()


class _CountedSync(httpx.BaseTransport):
    def __init__(self, label: str, counter: RequestCounter, inner: httpx.BaseTransport) -> None:
        self._label, self._counter, self._inner = label, counter, inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            resp = self._inner.handle_request(request)
        except Exception:
            self._counter.count(self._label, "error")
            raise
        self._counter.count(self._label, outcome(resp.status_code))
        return resp

    def close(self) -> None:
        self._inner.close()


def counted_transport(
    label: str, counter: RequestCounter, inner: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncBaseTransport:
    """An async transport that counts every request on `label` into `counter`."""
    return _CountedAsync(label, counter, inner or httpx.AsyncHTTPTransport())


def counted_sync_transport(
    label: str, counter: RequestCounter, inner: httpx.BaseTransport | None = None
) -> httpx.BaseTransport:
    """A sync transport that counts every request on `label` into `counter`."""
    return _CountedSync(label, counter, inner or httpx.HTTPTransport())


def async_client(
    *,
    label: str,
    counter: RequestCounter,
    timeout_s: float,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = False,
    inner: httpx.AsyncBaseTransport | None = None,
    **kw: Any,
) -> httpx.AsyncClient:
    """An `httpx.AsyncClient` whose every request is counted. `label` names the series: one per
    client, never per URL (a URL label is a series per request)."""
    return httpx.AsyncClient(
        timeout=timeout_s,
        headers=headers,
        follow_redirects=follow_redirects,
        transport=counted_transport(label, counter, inner),
        **kw,
    )


def sync_client(
    *,
    label: str,
    counter: RequestCounter,
    timeout_s: float,
    headers: Mapping[str, str] | None = None,
    follow_redirects: bool = False,
    inner: httpx.BaseTransport | None = None,
    **kw: Any,
) -> httpx.Client:
    """The sync twin of `async_client`."""
    return httpx.Client(
        timeout=timeout_s,
        headers=headers,
        follow_redirects=follow_redirects,
        transport=counted_sync_transport(label, counter, inner),
        **kw,
    )


def bearer(token: str | None) -> dict[str, str]:
    """`{"Authorization": "Bearer <token>"}`, or `{}` when the token is unset or blank."""
    tok = (token or "").strip()
    return {"Authorization": f"Bearer {tok}"} if tok else {}
