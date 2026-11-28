"""A query-string credential never reaches a log, an error, a hook or a recorded case (spec a, A4).

Both directions: the provider path is proven clean at DEBUG over every logger, and the same
capture DOES see the key when the request puts it on the URL itself without the filter, so the
clean result is the mechanism working, not a capture that sees nothing.
"""

from __future__ import annotations

import http.server
import importlib.util
import logging
import re
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import BaseModel

from market_ports import (
    Capability,
    FetchContext,
    Fetcher,
    Hooks,
    ProviderMisconfigured,
    QueryCredential,
    QuotesQuery,
    Receipt,
    RedactQueryFilter,
    RetryPolicy,
    VendorError,
    redact_http_logs,
)
from market_ports.credentials import HTTP_LOGGERS
from market_ports.models import Quote
from market_ports.provider import Provider
from market_ports.testing import replay_client, replay_transport

# Minted per run: a distinctive value no log line holds by chance, and no literal for a secret
# scanner to (rightly) flag.
KEY = f"key-{secrets.token_hex(12)}"
HOST = "v.invalid"


class _Echo(Fetcher[QuotesQuery, Quote]):
    query_model: ClassVar[type[BaseModel]] = QuotesQuery

    async def extract(self, query: QuotesQuery, ctx: FetchContext) -> Any:
        return await ctx.get_json(f"https://{HOST}/q", params={"s": ",".join(query.symbols)})

    def transform(self, query: QuotesQuery, data: Any, receipt: Receipt) -> list[Quote]:
        return []


QC = QueryCredential("api_key", "key", frozenset({HOST}))
VENDOR = Provider(name="vendor", credential_names=("key",), has={Capability.QUOTES: _Echo()}, query_credentials=(QC,))


def _text(records: list[logging.LogRecord]) -> str:
    return "\n".join(r.getMessage() + repr(r.args) + repr(r.__dict__) for r in records)


async def test_the_key_reaches_the_vendor_and_nothing_else(every_record: list[logging.LogRecord]) -> None:
    hooked: list[Any] = []
    transport, rec = replay_transport(
        {("GET", "/q"): [httpx.Response(503), httpx.Response(401), {"ok": 1}]},
    )
    hooks = Hooks(on_attempt_failed=hooked.append, on_result=hooked.append)
    async with VENDOR.bind(credentials={"key": KEY}, transport=transport, hooks=hooks) as bound:
        with pytest.raises(VendorError) as info:
            await bound.fetch(Capability.QUOTES, {"symbols": ["a"]})
    assert [r.url.params["api_key"] for r in rec.requests] == [KEY, KEY]  # the vendor got it
    assert len(every_record) > 0 and "HTTP Request" in _text(every_record)  # httpx did log
    assert KEY not in _text(every_record) and "api_key" not in _text(every_record)  # never on a logged URL
    assert KEY not in str(info.value) and KEY not in repr(info.value.__cause__) and KEY not in repr(hooked)


def _http_loggers() -> list[logging.Logger]:
    """Every httpx/httpcore logger: the named ones and every child that exists."""
    names = set(HTTP_LOGGERS) | {n for n in logging.root.manager.loggerDict if n.split(".")[0] in {"httpx", "httpcore"}}
    return [logging.getLogger(n) for n in sorted(names)]


@contextmanager
def _bare_http_loggers() -> Iterator[list[logging.Logger]]:
    """Every httpx/httpcore logger with NO filter inside the block; each one's own filters after.

    A test that installs or removes a redaction filter must not leave the process's loggers
    changed for the tests after it (a filter left on a leaf masks a later mutation).
    """
    loggers = _http_loggers()
    saved = [(lg, lg.filters[:]) for lg in loggers]
    for lg in loggers:
        lg.filters = []
    try:
        yield loggers
    finally:
        for lg, filters in saved:
            lg.filters = filters


@pytest.fixture
def bare_http_loggers() -> Iterator[list[logging.Logger]]:
    with _bare_http_loggers() as loggers:
        yield loggers


async def test_without_the_transport_the_same_capture_sees_the_key(
    every_record: list[logging.LogRecord], bare_http_loggers: list[logging.Logger]
) -> None:
    client, _ = replay_client({("GET", "/q"): {"ok": 1}})
    await client.get(f"https://{HOST}/q", params={"api_key": KEY})
    assert KEY in _text(every_record)  # the leak the transport exists to prevent
    every_record.clear()
    f = redact_http_logs(["api_key"])
    assert all(f in lg.filters for lg in bare_http_loggers)  # on every leaf, not just the parents
    await client.get(f"https://{HOST}/q", params={"api_key": KEY})
    assert KEY not in _text(every_record) and "api_key=REDACTED" in _text(every_record)
    await client.aclose()


def test_the_bare_loggers_block_puts_every_logger_s_filters_back() -> None:
    before = {lg.name: lg.filters[:] for lg in _http_loggers()}
    with _bare_http_loggers() as loggers:
        assert {lg.name for lg in loggers} >= set(HTTP_LOGGERS) and all(lg.filters == [] for lg in loggers)
        redact_http_logs(["x"])
    assert {lg.name: lg.filters for lg in _http_loggers()} == before


def test_the_filter_masks_only_the_named_parameters() -> None:
    f = RedactQueryFilter(["api_key", "token"])
    rec = logging.LogRecord(
        "httpx", logging.INFO, "", 0, "GET %s", ("https://h/x?a=1&API_KEY=s&my_token=t&token=u#f",), None
    )
    assert f.filter(rec) and rec.getMessage() == "GET https://h/x?a=1&API_KEY=REDACTED&my_token=t&token=REDACTED#f"
    untouched = logging.LogRecord("x", logging.INFO, "", 0, "nothing %s", ("here",), None)
    assert RedactQueryFilter([]).filter(untouched) and RedactQueryFilter(["k"]).filter(untouched)
    assert untouched.args == ("here",)


async def test_the_key_is_not_sent_to_another_host() -> None:
    transport, rec = replay_transport({("GET", "/q"): {"ok": 1}})
    async with VENDOR.bind(credentials={"key": KEY}, transport=transport) as bound:
        await bound.context.client.get("https://elsewhere.invalid/q")
    assert "api_key" not in rec.requests[0].url.params


def test_a_provider_with_query_credentials_refuses_a_caller_client() -> None:
    with pytest.raises(ValueError, match="pass `transport=`, not `client=`, for its query-string credentials"):
        VENDOR.bind(credentials={"key": KEY}, client=httpx.AsyncClient())
    with pytest.raises(ValueError, match="for a transport"):
        Provider(name="p").bind(
            client=httpx.AsyncClient(), transport=httpx.MockTransport(lambda r: httpx.Response(200))
        )


def test_query_credentials_are_declared_whole() -> None:
    with pytest.raises(ValueError, match="needs a param"):
        QueryCredential("api_key", "key", frozenset())
    with pytest.raises(ProviderMisconfigured, match="names unknown 'ghost'"):
        Provider(
            name="p", credential_names=("key",), query_credentials=(QueryCredential("k", "ghost", frozenset({HOST})),)
        )


class _Echo503(http.server.BaseHTTPRequestHandler):
    """Answers 503 with the request's own path and query in `Location` and the body."""

    def do_GET(self) -> None:
        self.send_response(503)
        self.send_header("Location", self.path)
        self.end_headers()
        self.wfile.write(self.path.encode())

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def echo_server() -> Iterator[str]:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Echo503)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


async def test_a_real_transport_s_debug_trace_never_carries_the_key(
    every_record: list[logging.LogRecord], echo_server: str
) -> None:
    """httpcore logs on its LEAF loggers (`httpcore.http11` quotes the response headers at DEBUG).

    A filter on the parent `httpcore` never sees those records; this runs a real socket so the
    leaf records exist, and asserts they were produced (the capture is not blind) and are clean.
    """

    class Get(_Echo):
        async def extract(self, query: QuotesQuery, ctx: FetchContext) -> Any:
            return await ctx.get_json(f"{echo_server}/q", params={"s": "a"})

    qc = QueryCredential("api_key", "key", frozenset({"127.0.0.1"}))
    vendor = Provider(name="vendor", credential_names=("key",), has={Capability.QUOTES: Get()}, query_credentials=(qc,))
    async with vendor.bind(credentials={"key": KEY}, retry=RetryPolicy(attempts=1)) as bound:
        with pytest.raises(VendorError):
            await bound.fetch(Capability.QUOTES, {"symbols": ["a"]})
    leaf = [r for r in every_record if r.name == "httpcore.http11" and "Location" in r.getMessage()]
    assert leaf, "no httpcore.http11 header trace captured: the check would pass blind"
    assert "api_key=REDACTED" in _text(leaf)  # the server echoed it; the filter masked it
    assert KEY not in _text(every_record)


def test_http_loggers_names_every_logger_httpx_and_httpcore_define() -> None:
    """A new httpcore logger would be a leaf no filter sits on: fail here, not in a log."""
    found: set[str] = set()
    for package in ("httpx", "httpcore"):
        spec = importlib.util.find_spec(package)
        assert spec is not None and spec.origin is not None
        for path in Path(spec.origin).parent.rglob("*.py"):
            found |= set(re.findall(r"""getLogger\(\s*["']([\w.]+)["']""", path.read_text(encoding="utf-8")))
    assert {"httpx", "httpcore.http11"} <= found  # the scan itself works
    assert found <= set(HTTP_LOGGERS), f"unfiltered: {sorted(found - set(HTTP_LOGGERS))}"
