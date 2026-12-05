"""Shared test helpers: the bundled profile as data, and an `Upstream` with no network."""

from __future__ import annotations

import copy
import hashlib
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

from serve_profiles.schema import Profile
from serve_profiles.upstream import Asset, Release, UpstreamError

BUNDLED = "16gb-blackwell"


def bundled_text() -> str:
    return (resources.files("serve_profiles") / "profiles" / f"{BUNDLED}.toml").read_text(encoding="utf-8")


def data() -> dict[str, Any]:
    """The bundled profile as a fresh, mutable dict."""
    return copy.deepcopy(tomllib.loads(bundled_text()))


def profile(d: dict[str, Any] | None = None) -> Profile:
    return Profile.model_validate(data() if d is None else d)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def asset(name: str, url: str = "", digest: str | None = "0" * 64) -> Asset:
    return Asset(name=name, url=url or f"https://example.invalid/{name}", sha256=digest)


@dataclass
class FakeUpstream:
    """Releases by (repo, tag); texts by URL; `fail` raises UpstreamError on every read."""

    releases: dict[tuple[str, str], Release] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    fail: bool = False
    asked: list[str] = field(default_factory=list)

    def release(self, repo: str, tag: str) -> Release | None:
        self.asked.append(f"{repo}@{tag}")
        if self.fail:
            raise UpstreamError("offline")
        return self.releases.get((repo, tag))

    def text(self, url: str) -> str:
        if self.fail:
            raise UpstreamError("offline")
        return self.texts[url]

    def add(self, repo: str, tag: str, *assets: Asset, prerelease: bool = False) -> None:
        self.releases[(repo, tag)] = Release(tag=tag, prerelease=prerelease, assets={a.name: a for a in assets})


def consistent_upstream() -> FakeUpstream:
    """What upstream published for the bundled pins (stable v1.0.0 ships b12359, CUDA 13.5 built)."""
    up = FakeUpstream()
    up.add("ggml-org/llama.cpp", "v1.0.0", asset("nightly-tag.txt", "https://example.invalid/tag"))
    up.texts["https://example.invalid/tag"] = "b12359\n"
    up.add(
        "ggml-org/llama.cpp",
        "b12359",
        asset("llama-b12359-bin-win-cuda-13.5-x64.zip"),
        asset("cudart-llama-bin-win-cuda-13.5-x64.zip"),
        asset("llama-b12359-bin-win-cuda-12.4-x64.zip"),
        prerelease=True,
    )
    up.add("mostlygeek/llama-swap", "v277", asset("llama-swap_277_linux_amd64.tar.gz"))
    return up
