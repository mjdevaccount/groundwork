"""Downloads the smoke needs, each verified against a sha256 before use, into a reusable cache.

A file already in the cache is reused only when its sha256 still matches; a fresh download is
written beside its final name and moved into place only after it verified. A release asset whose
upstream reports no digest is refused, never run unverified. Every failure raises `FetchError`:
the caller reports "could not look", never a pass.
"""

from __future__ import annotations

import hashlib
import http.client
import shutil
import tarfile
import urllib.request
import zipfile
from typing import TYPE_CHECKING

from serve_profiles.upstream import UpstreamError

if TYPE_CHECKING:
    from pathlib import Path

    from serve_profiles.upstream import Upstream

_CHUNK = 1 << 20
_TIMEOUT_S = 120.0


class FetchError(Exception):
    """A download, its verification or its extraction did not finish."""


def sha256_of(path: Path) -> str:
    """The sha256 of a file, hex."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def fetch_url(url: str, sha256: str, dest: Path) -> Path:
    """``dest``, holding the bytes at ``url`` whose sha256 is ``sha256``.

    Raises:
        FetchError: the download failed or its sha256 is not ``sha256``.
    """
    if dest.is_file() and sha256_of(dest) == sha256:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "serve-profiles"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as r, part.open("wb") as out:
            shutil.copyfileobj(r, out, _CHUNK)
    except (OSError, http.client.HTTPException) as e:  # URLError and HTTPError are OSErrors
        part.unlink(missing_ok=True)
        raise FetchError(f"download {url}: {e}") from e
    got = sha256_of(part)
    if got != sha256:
        part.unlink()
        raise FetchError(f"download {url}: sha256 {got}, pinned {sha256}")
    part.replace(dest)
    return dest


def fetch_asset(upstream: Upstream, repo: str, tag: str, name: str, cache: Path) -> Path:
    """The release asset ``name`` of ``repo`` at ``tag``, verified against upstream's digest.

    Raises:
        FetchError: no such release or asset, no digest to verify it by, or the download failed.
    """
    try:
        rel = upstream.release(repo, tag)
    except UpstreamError as e:
        raise FetchError(str(e)) from e
    if rel is None:
        raise FetchError(f"{repo} has no release {tag}")
    asset = rel.assets.get(name)
    if asset is None:
        raise FetchError(f"{repo} {tag} publishes no asset {name}")
    if asset.sha256 is None:
        raise FetchError(f"{repo} {tag} reports no sha256 for {name}; refusing an unverified binary")
    return fetch_url(asset.url, asset.sha256, cache / name)


def extract(archive: Path, into: Path) -> Path:
    """Unpack a ``.zip`` or ``.tar.gz`` into a fresh ``into`` and return it.

    Raises:
        FetchError: the archive is neither, or does not unpack.
    """
    try:
        if into.exists():
            shutil.rmtree(into)
        into.mkdir(parents=True)
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                z.extractall(into)  # zipfile strips `..` and absolute parts: nothing lands outside `into`
        elif archive.name.endswith(".tar.gz"):
            with tarfile.open(archive, "r:gz") as t:
                t.extractall(into, filter="data")
        else:
            raise FetchError(f"{archive.name}: not a .zip or .tar.gz")
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as e:
        raise FetchError(f"extract {archive.name}: {e}") from e
    return into


def find_program(root: Path, name: str) -> Path:
    """The executable ``name`` (or ``name.exe``) somewhere under ``root``.

    Raises:
        FetchError: there is none.
    """
    for candidate in (name, f"{name}.exe"):
        hits = sorted(p for p in root.rglob(candidate) if p.is_file())
        if hits:
            return hits[0].resolve()
    raise FetchError(f"no {name} under {root}")
