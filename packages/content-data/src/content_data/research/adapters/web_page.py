"""web_page -- the research service's direct page fetch (the crawl4ai fallback), SSRF-guarded.

A page fetch takes an ARBITRARY url chosen by a model whose context is full of untrusted web text,
so a page can simply instruct it to fetch something. Without this guard an injected page could
pivot the fetcher into the LAN (router admin, NAS, other services) or at cloud metadata addresses
and exfiltrate what it read through a second fetch. Fail CLOSED: anything that does not resolve to
a public address is refused, and EVERY redirect hop is re-checked (a public URL that 302s to
a link-local metadata address would otherwise walk past the entry check). Counted as client `research_web`.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
import urllib.parse
from dataclasses import dataclass

import httpx

from content_data.research.domain.chunking import FETCH_HARD_CAP, clean_page
from platform_kit.http import RequestCounter, sync_client

TIMEOUT_S = 12.0
READ_CAP = 1_500_000  # bytes read off the wire (bounds the network; FETCH_HARD_CAP bounds the work)
MAX_REDIRECTS = 5
_VERDICT_TTL_S = 300.0
_verdicts: dict[str, tuple[float, bool]] = {}


class FetchRefused(Exception):
    """A hop resolved to a private / loopback / unresolvable address."""


def is_internal_host(host: str | None) -> bool:
    """True when `host` is empty, unresolvable, or resolves to ANY non-public address."""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return True
    hit = _verdicts.get(host)
    if hit is not None and time.time() - hit[0] < _VERDICT_TTL_S:
        return hit[1]
    verdict = True
    try:
        verdict = False
        for info in socket.getaddrinfo(host, None):
            try:
                ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
            except ValueError:
                verdict = True
                break
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
                or ip.is_unspecified
            ):
                verdict = True
                break
    except OSError:
        verdict = True  # unresolvable -> refuse
    _verdicts[host] = (time.time(), verdict)
    return verdict


@dataclass(frozen=True)
class UserAgents:
    """Who the fetcher says it is, per host family. SEC fair access wants a contact (`sec_contact`;
    `sec_fallback` without one); reddit blocks browser-spoof agents and wants
    `<platform>:<app>:<version> (<who>)`; everyone else gets a plain browser token."""

    sec_contact: str = ""
    sec_fallback: str = "personal research"
    reddit: str = "server:news-research:v0.1 (personal project)"
    browser: str = "Mozilla/5.0"

    def for_url(self, url: str) -> str:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if _on(host, "sec.gov"):
            return f"{self.sec_contact} personal research" if self.sec_contact else self.sec_fallback
        if _on(host, "reddit.com"):
            return self.reddit
        return self.browser


def _on(host: str, domain: str) -> bool:
    """`host` IS `domain` or a subdomain of it -- never a lookalike that merely ends in it."""
    return host == domain or host.endswith("." + domain)


def html_to_text(html: str) -> str:
    """Strip script/style/chrome blocks and tags, keep block breaks, clean, cap at FETCH_HARD_CAP."""
    html = re.sub(r"<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|table)>", "\n", html)
    return clean_page(re.sub(r"<[^>]+>", " ", html))[:FETCH_HARD_CAP]


class WebPage:
    def __init__(
        self,
        agents: UserAgents = UserAgents(),
        *,
        counter: RequestCounter,
        inner: httpx.BaseTransport | None = None,
    ):
        self.agents = agents
        self._http = sync_client(label="research_web", counter=counter, timeout_s=TIMEOUT_S, inner=inner)

    def fetch_text(self, url: str) -> str:
        """Cleaned page text. Raises FetchRefused for an internal hop, httpx errors otherwise.
        The caller has already cleared the ENTRY url; this re-checks every redirect target."""
        for _ in range(MAX_REDIRECTS + 1):
            with self._http.stream("GET", url, headers={"User-Agent": self.agents.for_url(url)}) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urllib.parse.urljoin(url, r.headers["location"])
                    if is_internal_host(urllib.parse.urlparse(url).hostname):
                        raise FetchRefused(f"redirect to an internal address: {url[:90]}")
                    continue
                r.raise_for_status()
                raw = bytearray()
                for chunk in r.iter_bytes():
                    raw += chunk
                    if len(raw) >= READ_CAP:
                        break
                return html_to_text(bytes(raw[:READ_CAP]).decode(r.encoding or "utf-8", errors="replace"))
        raise httpx.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")
