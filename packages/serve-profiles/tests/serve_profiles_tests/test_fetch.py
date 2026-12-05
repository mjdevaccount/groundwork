"""Downloads are verified before use, cached, and every failure is FetchError (could not look)."""

from __future__ import annotations

import io
import tarfile
import zipfile
from typing import TYPE_CHECKING

import pytest

from serve_profiles import fetch
from serve_profiles.fetch import FetchError

from ._fakes import FakeUpstream, asset, sha

if TYPE_CHECKING:
    from pathlib import Path


def _file(tmp_path: Path, name: str, body: bytes) -> str:
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    (src / name).write_bytes(body)
    return (src / name).as_uri()


def test_fetch_url_verifies_then_reuses_the_cache(tmp_path: Path) -> None:
    url = _file(tmp_path, "m.gguf", b"weights")
    dest = tmp_path / "cache" / "m.gguf"
    assert fetch.fetch_url(url, sha(b"weights"), dest).read_bytes() == b"weights"
    (tmp_path / "src" / "m.gguf").unlink()  # the second call must not need the source
    assert fetch.fetch_url(url, sha(b"weights"), dest) == dest
    assert not dest.with_name("m.gguf.part").exists()


def test_a_wrong_digest_is_refused_and_leaves_nothing(tmp_path: Path) -> None:
    url = _file(tmp_path, "m.gguf", b"tampered")
    dest = tmp_path / "cache" / "m.gguf"
    with pytest.raises(FetchError, match="pinned"):
        fetch.fetch_url(url, sha(b"weights"), dest)
    assert list((tmp_path / "cache").iterdir()) == []


def test_a_stale_cache_entry_is_downloaded_again(tmp_path: Path) -> None:
    url = _file(tmp_path, "m.gguf", b"weights")
    dest = tmp_path / "m.gguf"
    dest.write_bytes(b"old")
    assert fetch.fetch_url(url, sha(b"weights"), dest).read_bytes() == b"weights"


def test_a_failed_download_is_fetch_error(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="download"):
        fetch.fetch_url((tmp_path / "absent").as_uri(), "0" * 64, tmp_path / "c" / "x")


def test_fetch_asset_uses_the_reported_digest(tmp_path: Path) -> None:
    up = FakeUpstream()
    up.add("o/r", "v1", asset("a.zip", _file(tmp_path, "a.zip", b"zip"), sha(b"zip")))
    assert fetch.fetch_asset(up, "o/r", "v1", "a.zip", tmp_path / "c").read_bytes() == b"zip"


def test_fetch_asset_refuses_what_it_cannot_verify(tmp_path: Path) -> None:
    up = FakeUpstream()
    up.add("o/r", "v1", asset("a.zip", digest=None))
    with pytest.raises(FetchError, match="no sha256"):
        fetch.fetch_asset(up, "o/r", "v1", "a.zip", tmp_path)
    with pytest.raises(FetchError, match="no asset"):
        fetch.fetch_asset(up, "o/r", "v1", "b.zip", tmp_path)
    with pytest.raises(FetchError, match="no release"):
        fetch.fetch_asset(up, "o/r", "v2", "a.zip", tmp_path)
    with pytest.raises(FetchError, match="offline"):
        fetch.fetch_asset(FakeUpstream(fail=True), "o/r", "v1", "a.zip", tmp_path)


def test_extract_a_zip_and_a_tarball(tmp_path: Path) -> None:
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("bin/llama-server.exe", "x")
    out = fetch.extract(z, tmp_path / "z")
    assert fetch.find_program(out, "llama-server") == (out / "bin" / "llama-server.exe").resolve()
    t = tmp_path / "a.tar.gz"
    with tarfile.open(t, "w:gz") as tf:
        info = tarfile.TarInfo("build/bin/llama-server")
        info.size, info.mode = 1, 0o755
        tf.addfile(info, io.BytesIO(b"x"))
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "stale").write_text("left over")  # extract starts from an empty directory
    out = fetch.extract(t, tmp_path / "t")
    assert not (out / "stale").exists()
    assert fetch.find_program(out, "llama-server") == (out / "build" / "bin" / "llama-server").resolve()


def test_extract_refuses_what_it_cannot_unpack(tmp_path: Path) -> None:
    bad = tmp_path / "a.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(FetchError, match="extract"):
        fetch.extract(bad, tmp_path / "o")
    other = tmp_path / "a.7z"
    other.write_bytes(b"")
    with pytest.raises(FetchError, match=r"not a \.zip"):
        fetch.extract(other, tmp_path / "o")


def test_find_program_says_when_there_is_none(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="no llama-swap"):
        fetch.find_program(tmp_path, "llama-swap")
