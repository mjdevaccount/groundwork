"""Reach -- the reachability probe behind the research service's /readyz (`usecases.readiness.Probe`).

ANY HTTP status counts as up: crawl4ai's /md is POST-only and SearXNG's root redirects, so a
4xx/405 still proves something is listening. Only a transport error is down. Counted as client
`research_deps`.
"""

from __future__ import annotations

from typing import Any

import httpx

from platform_kit.http import RequestCounter, sync_client

TIMEOUT_S = 3.0


class Reach:
    def __init__(self, *, counter: RequestCounter, inner: httpx.BaseTransport | None = None):
        self._http = sync_client(
            label="research_deps",
            counter=counter,
            timeout_s=TIMEOUT_S,
            headers={"X-Forwarded-For": "127.0.0.1"},
            inner=inner,
        )

    def __call__(self, url: str) -> dict[str, Any]:
        try:
            return {"up": True, "status": self._http.get(url).status_code}
        except httpx.HTTPError as exc:
            return {"up": False, "error": type(exc).__name__}
