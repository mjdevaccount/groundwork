"""What upstream published: GitHub releases, read over its REST API with the standard library.

`Upstream` is the port the checks and the smoke read through; `GitHub` is its one adapter. A tag
upstream does not have is an ANSWER (``release`` returns ``None``); anything that stops the read
(no network, a 5xx, a body that is not the expected JSON) raises `UpstreamError`, which every
caller turns into "could not look", never a pass.
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

#: The repositories the pins name.
LLAMA_CPP = "ggml-org/llama.cpp"
LLAMA_SWAP = "mostlygeek/llama-swap"

_USER_AGENT = "serve-profiles"
_TIMEOUT_S = 30.0


class UpstreamError(Exception):
    """The read did not finish: nothing was learned about what upstream published."""


class _NotFound(UpstreamError):
    """A 404: for a release tag that is an answer, for anything else a read that did not finish."""


@dataclass(frozen=True)
class Asset:
    """One release asset: its name, its download URL, and the sha256 upstream reports (if any)."""

    name: str
    url: str
    sha256: str | None


@dataclass(frozen=True)
class Release:
    """One release: its tag, whether it is a prerelease, and its assets by name."""

    tag: str
    prerelease: bool
    assets: dict[str, Asset]


class Upstream(Protocol):
    """Read access to published releases."""

    def release(self, repo: str, tag: str) -> Release | None:
        """The release of ``repo`` tagged ``tag``, or ``None`` when there is no such release."""
        ...

    def text(self, url: str) -> str:
        """The body at ``url`` as text (a small asset)."""
        ...


def _asset(raw: object) -> Asset:
    if not isinstance(raw, dict):
        raise UpstreamError(f"an asset is not an object: {raw!r}")
    name, url, digest = raw.get("name"), raw.get("browser_download_url"), raw.get("digest")
    if not isinstance(name, str) or not isinstance(url, str):
        raise UpstreamError(f"an asset has no name or download URL: {raw!r}")
    sha = digest.removeprefix("sha256:") if isinstance(digest, str) and digest.startswith("sha256:") else None
    return Asset(name=name, url=url, sha256=sha)


def parse_release(raw: object) -> Release:
    """A `Release` from the GitHub REST API's release object.

    Raises:
        UpstreamError: the object does not have the fields a release has.
    """
    if not isinstance(raw, dict):
        raise UpstreamError("the release is not a JSON object")
    tag, pre, assets = raw.get("tag_name"), raw.get("prerelease"), raw.get("assets")
    if not isinstance(tag, str) or not isinstance(pre, bool) or not isinstance(assets, list):
        raise UpstreamError("the release has no tag_name, prerelease or assets field")
    parsed = [_asset(a) for a in assets]
    return Release(tag=tag, prerelease=pre, assets={a.name: a for a in parsed})


class GitHub:
    """`Upstream` over the GitHub REST API.

    Args:
        token: a token for the API's higher rate limit; by default ``GH_TOKEN`` or ``GITHUB_TOKEN``
            from the environment, else none (public reads work without one).
        api: the API base URL.
    """

    def __init__(self, token: str | None = None, api: str = "https://api.github.com") -> None:
        self._token = token if token is not None else os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self._api = api.rstrip("/")

    def _get(self, url: str, accept: str, *, api: bool) -> bytes:
        headers = {"User-Agent": _USER_AGENT, "Accept": accept}
        if api and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=_TIMEOUT_S) as r:
                body: bytes = r.read()
                return body
        except urllib.error.HTTPError as e:
            e.close()  # the error holds the response body open
            raise (_NotFound if e.code == 404 else UpstreamError)(f"GET {url}: HTTP {e.code}") from None
        except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
            raise UpstreamError(f"GET {url}: {e}") from e

    def release(self, repo: str, tag: str) -> Release | None:
        """The release of ``repo`` tagged ``tag``, or ``None`` on a 404."""
        url = f"{self._api}/repos/{repo}/releases/tags/{tag}"
        try:
            body = self._get(url, "application/vnd.github+json", api=True)
        except _NotFound:
            return None
        try:
            return parse_release(json.loads(body))
        except ValueError as e:
            raise UpstreamError(f"GET {url}: not JSON ({e})") from e

    def text(self, url: str) -> str:
        """The body at ``url``, decoded as UTF-8 (a 404 is a read that did not finish here)."""
        body = self._get(url, "application/octet-stream", api=False)
        return body.decode("utf-8", errors="replace")
