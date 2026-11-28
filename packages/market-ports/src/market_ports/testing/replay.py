"""An `httpx.AsyncClient` that answers from recorded payloads: test `extract` with no network."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

__all__ = ["Recorded", "replay_client", "replay_transport"]


def _plain(o: Any) -> Any:
    # A recorded body read with exact decimals goes back on the wire as JSON numbers. A vendor
    # number has far fewer than 15 significant digits, so the float's shortest repr is exact.
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, Mapping):
        return {k: _plain(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_plain(v) for v in o]
    return o


def _dumps(body: Any) -> bytes:
    return json.dumps(_plain(body)).encode()


@dataclass
class Recorded:
    """Recorded answers by `(METHOD, path)`, and the requests the client received.

    Values are a JSON-able body (status 200), an `httpx.Response`, a list of either (served in
    order, the last one repeating), or a callable taking the `httpx.Request`.

    Attributes:
        routes: the answers.
        requests: every request received, in order.
    """

    routes: Mapping[tuple[str, str], Any]
    requests: list[httpx.Request] = field(default_factory=list)
    _served: dict[tuple[str, str], int] = field(default_factory=dict)

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request (the `httpx.MockTransport` handler). Unknown routes answer 404."""
        self.requests.append(request)
        key = (request.method, request.url.path)
        answer = self.routes.get(key)
        if answer is None:
            return httpx.Response(404, json={"error": f"no recorded answer for {key}"})
        if isinstance(answer, list):
            n = self._served.get(key, 0)
            self._served[key] = n + 1
            answer = answer[min(n, len(answer) - 1)]
        if callable(answer) and not isinstance(answer, httpx.Response):
            fn: Callable[[httpx.Request], Any] = answer
            answer = fn(request)
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, content=_dumps(answer), headers={"Content-Type": "application/json"})


def replay_transport(routes: Mapping[tuple[str, str], Any]) -> tuple[httpx.MockTransport, Recorded]:
    """A transport that answers from `routes`, for `Provider.bind(transport=...)`; and its log.

    The form to use for a provider with query-string credentials, whose `bind` refuses a client.
    """
    rec = Recorded(routes)
    return httpx.MockTransport(rec.handle), rec


def replay_client(routes: Mapping[tuple[str, str], Any], *, base_url: str = "") -> tuple[httpx.AsyncClient, Recorded]:
    """A client whose transport answers from `routes`; returns it and the `Recorded` log."""
    transport, rec = replay_transport(routes)
    return httpx.AsyncClient(transport=transport, base_url=base_url), rec
