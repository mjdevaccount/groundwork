"""readiness -- can the research middleware reach what a request needs? (a readiness probe, a beat).

A socket that accepts proves nothing; a middleware with a dead model server behind it looks
perfectly healthy. The model server is the only HARD dependency (nothing can be answered without
it); search and fetch degrade an answer rather than stopping the service.

`search_hop_up` is the HEARTBEAT's question, deliberately not readiness's: the model host being
down must not read as this process dying. The beat says "this process serves search", which it
does with the model host off.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

#: url -> {"up": bool, "status"?: int, "error"?: str}; ANY HTTP status is up (research_deps.Reach).
Probe = Callable[[str], dict[str, Any]]


@dataclass(frozen=True)
class Upstreams:
    llama: str  # the OpenAI-wire base, ".../v1"
    searx: str  # the /search URL
    crawl4ai: str  # the /md URL

    @property
    def searx_root(self) -> str:
        return self.searx[: -len("/search")] if self.searx.endswith("/search") else self.searx


def readiness(probe: Probe, up: Upstreams) -> tuple[bool, dict[str, dict[str, Any]]]:
    deps = {
        "llama": probe(up.llama.rstrip("/") + "/models"),
        "searx": probe(up.searx_root),
        "crawl4ai": probe(up.crawl4ai),
    }
    return bool(deps["llama"]["up"]), deps


def search_hop_up(probe: Probe, up: Upstreams) -> bool:
    """SearXNG answers below 500: a 5xx is a SearXNG that is up and broken, not a search hop."""
    r = probe(up.searx_root)
    return bool(r["up"]) and int(r.get("status") or 0) < 500
