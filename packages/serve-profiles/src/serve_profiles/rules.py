"""The rules a profile is held to: offline (`validate`) and against what upstream published (`check`).

Each rule returns findings (strings); an empty list is clean. The schema already refused a manifest
that is malformed; these are the policy rules a well-formed manifest can still break.

The pin rules port the release/build/CUDA consistency check a box's CI held before this package:

1. ``llama_cpp_release`` is a published, non-prerelease tag of llama.cpp.
2. Its ``nightly-tag.txt`` asset names exactly ``llama_cpp_build``.
3. That build publishes the CUDA build archive AND the CUDA runtime archive for ``cuda`` on the
   profile's platform.
4. ``llama_cpp_skip`` (optional) is ABOVE the release: a skip at or below it is stale. A profile
   whose release IS the skip gets one finding, "close this change", and nothing else: listing
   the edits that would turn it green is an instruction to take the release the profile refuses.
5. Each key appears once, in strict form: TOML refuses a duplicate key, and the schema's patterns
   refuse a value with anything trailing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from serve_profiles.schema import Evidence  # `Proof` is a dataclass: its annotations resolve at runtime
from serve_profiles.upstream import LLAMA_CPP, LLAMA_SWAP

if TYPE_CHECKING:
    from serve_profiles.schema import Pins, Profile
    from serve_profiles.upstream import Upstream


def _version(tag: str) -> tuple[int, ...]:
    return tuple(int(p) for p in tag.removeprefix("v").split("."))


_CLOSE = "close this change"


def skip_findings(pins: Pins) -> list[str]:
    """Rule 4: the skip, if any, is a stable tag above the release."""
    skip, release = pins.llama_cpp_skip, pins.llama_cpp_release
    if skip is None:
        return []
    if _version(skip) == _version(release):
        return [
            f"llama_cpp_release={release} is the release llama_cpp_skip says NOT to take - {_CLOSE}. "
            "Only if the reason in its known_bad row is resolved: take it on purpose in a change that deletes "
            "llama_cpp_skip and sets llama_cpp_build"
        ]
    if _version(skip) < _version(release):
        return [f"llama_cpp_skip={skip} is at or below llama_cpp_release={release} - the skip is stale; delete it"]
    return []


def cuda_assets(platform: str, build: str, cuda: str) -> tuple[str, str]:
    """The (build archive, CUDA runtime archive) names llama.cpp publishes for one CUDA build."""
    if platform == "win-x64":
        return f"llama-{build}-bin-win-cuda-{cuda}-x64.zip", f"cudart-llama-bin-win-cuda-{cuda}-x64.zip"
    return f"llama-{build}-bin-ubuntu-cuda-{cuda}-x64.tar.gz", f"cudart-llama-{build}-bin-ubuntu-cuda-{cuda}-x64.tar.gz"


def _offered(platform: str, assets: list[str]) -> list[str]:
    pattern = (
        r"^llama-b\d+-bin-win-cuda-([\d.]+)-x64\.zip$"
        if platform == "win-x64"
        else (r"^llama-b\d+-bin-ubuntu-cuda-([\d.]+)-x64\.tar\.gz$")
    )
    return sorted({m.group(1) for a in assets if (m := re.match(pattern, a))})


def pin_set_findings(
    pins: Pins, platform: str, *, prerelease: bool, nightly_tag: str, build_assets: list[str]
) -> list[str]:
    """Rules 1-3, pure: the pins against what upstream said about them."""
    out: list[str] = []
    rel, build, cuda = pins.llama_cpp_release, pins.llama_cpp_build, pins.cuda
    if prerelease:
        out.append(f"llama_cpp_release={rel} is a PRERELEASE upstream; pin a stable vX.Y.Z")
    named = nightly_tag.strip()
    if not re.fullmatch(r"b\d+", named):
        out.append(f"llama_cpp_release={rel} names no b-build (nightly-tag.txt read {named!r})")
    elif named != build:
        out.append(f"llama_cpp_release={rel} ships {named}, but llama_cpp_build={build} - set llama_cpp_build={named}")
    else:
        missing = [a for a in cuda_assets(platform, build, cuda) if a not in build_assets]
        if missing:
            offered = _offered(platform, build_assets)
            out.append(
                f"{build} has no {' / '.join(missing)} - cuda={cuda} is not built; "
                f"{platform} CUDA on offer: {', '.join(offered) if offered else 'none'}"
            )
    return out


def check_pins(profile: Profile, upstream: Upstream) -> list[str]:
    """The pin rules that read upstream (the skip rule is offline, in `validate`). Returns findings.

    Raises:
        UpstreamError: upstream could not be read (could not look).
    """
    pins = profile.pins
    rel = upstream.release(LLAMA_CPP, pins.llama_cpp_release)
    if rel is None:
        return [f"llama_cpp_release={pins.llama_cpp_release} is not a release of {LLAMA_CPP}"]
    tag_asset = rel.assets.get("nightly-tag.txt")
    nightly = upstream.text(tag_asset.url) if tag_asset is not None else ""
    build_assets: list[str] = []
    if nightly.strip() == pins.llama_cpp_build:
        build_rel = upstream.release(LLAMA_CPP, pins.llama_cpp_build)
        build_assets = sorted(build_rel.assets) if build_rel is not None else []
    out = pin_set_findings(
        pins, profile.hardware.platform, prerelease=rel.prerelease, nightly_tag=nightly, build_assets=build_assets
    )
    swap = upstream.release(LLAMA_SWAP, pins.llama_swap)
    if swap is None:
        out.append(f"llama_swap={pins.llama_swap} is not a release of {LLAMA_SWAP}")
    elif swap.prerelease:
        out.append(f"llama_swap={pins.llama_swap} is a PRERELEASE upstream")
    return out


def known_bad_findings(profile: Profile) -> list[str]:
    """No pin or model flag is one the profile itself refuses, and a skip says why."""
    pins, out = profile.pins, []
    for row in profile.known_bad:
        if row.kind == "cuda" and pins.cuda in row.versions:
            out.append(f"cuda={pins.cuda} is known bad ({row.id}): {row.why}")
        if row.kind == "llama_cpp" and {pins.llama_cpp_release, pins.llama_cpp_build} & set(row.versions):
            out.append(
                f"llama.cpp {pins.llama_cpp_release} ({pins.llama_cpp_build}) is known bad ({row.id}): {row.why}"
            )
        if row.kind == "flag":
            for m in profile.models:
                if m.flag(row.flag or "") is not None and (m.mmproj is not None or not row.with_mmproj):
                    out.append(f"model {m.id} carries {row.flag}, known bad ({row.id}): {row.why}")
    skip = pins.llama_cpp_skip
    if skip is not None and not any(r.kind == "llama_cpp" and skip in r.versions for r in profile.known_bad):
        out.append(f"llama_cpp_skip={skip} has no llama_cpp known_bad row saying why it is skipped")
    return out


def validate(profile: Profile) -> list[str]:
    """Every offline rule."""
    return [*skip_findings(profile.pins), *known_bad_findings(profile)]


def check(profile: Profile, upstream: Upstream) -> list[str]:
    """`validate`, then `check_pins`; a release that takes the skip is ONE finding and reads nothing.

    Raises:
        UpstreamError: upstream could not be read (could not look).
    """
    found = validate(profile)
    taken = [f for f in found if _CLOSE in f]
    if taken:
        return taken
    return [*found, *check_pins(profile, upstream)]


@dataclass(frozen=True)
class Proof:
    """Whether the pinned tuple is proven: some evidence row was measured on exactly it."""

    status: Literal["proven", "unproven"]
    rows: tuple[Evidence, ...]


def proof(profile: Profile) -> Proof:
    """The evidence rows measured on the pinned tuple (llama.cpp build, CUDA, llama-swap), all three.

    A row that did not record one of the three (``None``) cannot prove it.
    """
    p = profile.pins
    rows = tuple(
        e
        for e in profile.evidence
        if (e.measured_on.llama_cpp_build, e.measured_on.cuda, e.measured_on.llama_swap)
        == (p.llama_cpp_build, p.cuda, p.llama_swap)
    )
    return Proof(status="proven" if rows else "unproven", rows=rows)
