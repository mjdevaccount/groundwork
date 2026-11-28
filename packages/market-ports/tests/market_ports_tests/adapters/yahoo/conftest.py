"""The yfinance tests' fixtures: an isolated yfinance cache, and the replayed wire."""

from __future__ import annotations

import gc
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import curl_cffi.requests as curl
import pytest
import yfinance as yf
from yfinance.data import YfData

from market_ports_tests.adapters.yahoo.yfwire import Stub, Wire


@pytest.fixture(autouse=True)
def _isolated_yfinance(tmp_path_factory: pytest.TempPathFactory) -> None:
    yf.set_tz_cache_location(str(tmp_path_factory.getbasetemp() / "yf-tz"))
    YfData.cache_get.cache_clear()  # yfinance caches past-window answers per process


@pytest.fixture(autouse=True)
def _reap_vendor_connections() -> Iterator[None]:
    """yfinance's caches hold one sqlite connection per worker thread (peewee's thread-local
    connection), and the adapter runs the vendor on worker threads. Each test's event loop retires
    its threads, so those connections are finalized unclosed, inside reference cycles, whenever the
    collector next runs. Collect them here, after this test's loop has closed, so the vendor's
    ResourceWarning never surfaces as an unraisable error in a later test of another package.
    """
    yield
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="unclosed database", category=ResourceWarning)
        gc.collect()


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[dict[str, Any]], Stub]], Wire]:
    def install(chart: Callable[[dict[str, Any]], Stub]) -> Wire:
        w = Wire(chart)

        def request(session: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Stub:
            return w(session, method, url, *args, **kwargs)

        monkeypatch.setattr(curl.Session, "request", request)
        return w

    return install
