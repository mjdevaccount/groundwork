"""The GitHub adapter against a local HTTP server: a 404 is an answer, everything else that stops
the read is UpstreamError."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest

from serve_profiles.upstream import Asset, GitHub, Release, UpstreamError, parse_release

if TYPE_CHECKING:
    from collections.abc import Iterator

RELEASE = {
    "tag_name": "v1.0.0",
    "prerelease": False,
    "assets": [
        {
            "name": "nightly-tag.txt",
            "browser_download_url": "{base}/dl/nightly-tag.txt",
            "digest": "sha256:" + "a" * 64,
        },
        {"name": "old.zip", "browser_download_url": "{base}/dl/old.zip", "digest": None},
    ],
}


class _Handler(BaseHTTPRequestHandler):
    routes: ClassVar[dict[str, tuple[int, bytes]]] = {}
    seen: ClassVar[list[tuple[str, str | None]]] = []

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.seen.append((self.path, self.headers.get("Authorization")))
        code, body = self.routes.get(self.path, (404, b"{}"))
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    _Handler.seen.clear()
    _Handler.routes = {
        "/repos/o/r/releases/tags/v1.0.0": (200, json.dumps(RELEASE).replace("{base}", base).encode()),
        "/repos/o/r/releases/tags/broken": (500, b""),
        "/repos/o/r/releases/tags/notjson": (200, b"<html>"),
        "/dl/nightly-tag.txt": (200, b"b12359\n"),
    }
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield base
    httpd.shutdown()
    httpd.server_close()


def test_a_release_is_read_with_its_digests(server: str) -> None:
    rel = GitHub(token="t0k", api=server + "/").release("o/r", "v1.0.0")
    assert rel == Release(
        tag="v1.0.0",
        prerelease=False,
        assets={
            "nightly-tag.txt": Asset("nightly-tag.txt", f"{server}/dl/nightly-tag.txt", "a" * 64),
            "old.zip": Asset("old.zip", f"{server}/dl/old.zip", None),
        },
    )
    assert _Handler.seen[-1] == ("/repos/o/r/releases/tags/v1.0.0", "Bearer t0k")


def test_a_missing_release_is_none(server: str) -> None:
    assert GitHub(token="", api=server).release("o/r", "v9.9.9") is None


def test_an_asset_text_is_read_without_the_token(server: str) -> None:
    assert GitHub(token="t0k", api=server).text(f"{server}/dl/nightly-tag.txt") == "b12359\n"
    assert _Handler.seen[-1] == ("/dl/nightly-tag.txt", None)


@pytest.mark.parametrize("tag", ["broken", "notjson"])
def test_a_read_that_did_not_finish_raises(server: str, tag: str) -> None:
    with pytest.raises(UpstreamError):
        GitHub(token="", api=server).release("o/r", tag)


def test_a_missing_text_and_a_dead_host_raise(server: str) -> None:
    with pytest.raises(UpstreamError, match="HTTP 404"):
        GitHub(token="", api=server).text(f"{server}/dl/none")
    with pytest.raises(UpstreamError):
        GitHub(token="", api="http://127.0.0.1:1").release("o/r", "v1")


def test_the_token_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "envtok")
    GitHub(api=server).release("o/r", "v1.0.0")
    assert _Handler.seen[-1][1] == "Bearer envtok"
    monkeypatch.delenv("GITHUB_TOKEN")
    GitHub(api=server).release("o/r", "v1.0.0")
    assert _Handler.seen[-1][1] is None


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"tag_name": "v1", "prerelease": "no", "assets": []},
        {"tag_name": "v1", "prerelease": False, "assets": [1]},
        {"tag_name": "v1", "prerelease": False, "assets": [{"name": "x"}]},
    ],
)
def test_a_malformed_release_is_refused(raw: object) -> None:
    with pytest.raises(UpstreamError):
        parse_release(raw)
