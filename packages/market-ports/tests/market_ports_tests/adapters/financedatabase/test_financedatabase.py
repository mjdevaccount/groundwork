"""The FinanceDatabase adapter: lookup order, the loaded-once cache, failure, and the provider path."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from market_ports import Capability, Instrument, InstrumentState, InstrumentStatus, VendorError
from market_ports.adapters.financedatabase import (
    CLASSES,
    FINANCEDATABASE,
    FinanceDatabaseInstruments,
    financedatabase_provider,
)

pl = pytest.importorskip("polars")

#: A tiny database: AAA is both an equity and an ETF (the equity wins), DUP is listed twice in
#: equities (its first row wins), and each class has a symbol of its own.
TABLES: dict[str, dict[str, list[Any]]] = {
    "Equities": {
        "symbol": ["AAA", "DUP", "DUP"],
        "name": ["Aaa Corp", "Dup first", "Dup second"],
        "sector": ["Tech", "nan", "Energy"],
        "zipcode": ["1", "2", "3"],
    },
    "ETFs": {"symbol": ["AAA", "EEE"], "name": ["Aaa ETF", "Eee ETF"], "family": [None, "Sponsor"]},
    "Indices": {"symbol": ["^III"], "name": ["An index"]},
    "Funds": {"symbol": ["FFFFX"], "name": ["A fund"]},
    "Currencies": {"symbol": ["EURUSD=X"], "name": ["EUR/USD"], "base_currency": ["EUR"]},
    "Cryptos": {"symbol": ["CCC-USD"], "name": ["Coin"], "currency": ["USD"]},
}


class _Loader:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail or set()

    def __call__(self, name: str) -> Any:
        self.calls.append(name)
        if name in self.fail:
            raise OSError(f"{name}: download refused")
        return pl.DataFrame(TABLES[name])


async def _fetch(fetcher_loader: _Loader, symbols: list[str]) -> list[Any]:
    async with financedatabase_provider(loader=fetcher_loader).bind() as bound:
        return await bound.fetch(Capability.INSTRUMENTS, {"symbols": symbols})


async def test_each_class_answers_first_hit_wins_and_unknown_is_not_found() -> None:
    rows = await _fetch(_Loader(), ["aaa", "DUP", "EEE", "^III", "FFFFX", "EURUSD=X", "CCC-USD", "NOPE"])
    got = [(r.symbol, r.asset_class.value, r.description) for r in rows if isinstance(r, Instrument)]
    assert got == [
        ("AAA", "equity", "Aaa Corp"),
        ("DUP", "equity", "Dup first"),
        ("EEE", "etf", "Eee ETF"),
        ("^III", "index", "An index"),
        ("FFFFX", "fund", "A fund"),
        ("EURUSD=X", "fx", "EUR/USD"),
        ("CCC-USD", "crypto", "Coin"),
    ]
    dup = next(r for r in rows if r.symbol == "DUP")
    assert dup.sector is None  # the FIRST row's "nan", not the second row's sector
    assert next(r for r in rows if r.symbol == "EEE").family == "Sponsor"
    assert next(r for r in rows if r.symbol == "CCC-USD").currency == "USD"
    (missing,) = [r for r in rows if isinstance(r, InstrumentStatus)]
    assert (missing.symbol, missing.state) == ("NOPE", InstrumentState.NOT_FOUND)
    assert [r.symbol for r in rows] == ["AAA", "DUP", "EEE", "^III", "FFFFX", "EURUSD=X", "CCC-USD", "NOPE"]


async def test_classes_load_once_and_only_their_needed_columns_are_kept() -> None:
    loader = _Loader()
    provider = financedatabase_provider(loader=loader)
    fetcher = provider.fetcher(Capability.INSTRUMENTS)
    assert isinstance(fetcher, FinanceDatabaseInstruments) and not fetcher.loaded
    async with provider.bind() as bound:
        await bound.fetch(Capability.INSTRUMENTS, {"symbols": ["AAA"]})
        await bound.fetch(Capability.INSTRUMENTS, {"symbols": ["EEE"]})
    assert loader.calls == [name for name, _, _ in CLASSES]
    assert fetcher.loaded
    assert "zipcode" not in fetcher.frames()["equities"].columns


def test_concurrent_first_lookups_load_once() -> None:
    loader = _Loader()
    fetcher = FinanceDatabaseInstruments(loader=loader)
    barrier = threading.Barrier(6)

    def go() -> None:
        barrier.wait()
        fetcher.lookup(["AAA"])

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(loader.calls) == len(CLASSES)


async def test_a_class_that_fails_to_load_is_a_vendor_error_never_not_found() -> None:
    loader = _Loader(fail={"Cryptos"})
    provider = financedatabase_provider(loader=loader)
    async with provider.bind() as bound:
        with pytest.raises(VendorError, match="financedatabase could not be read: OSError: Cryptos"):
            await bound.fetch(Capability.INSTRUMENTS, {"symbols": ["NOPE"]})
        assert not provider.fetcher(Capability.INSTRUMENTS).loaded  # nothing partial is kept
        loader.fail.clear()
        rows = await bound.fetch(Capability.INSTRUMENTS, {"symbols": ["NOPE"]})
    assert [type(r).__name__ for r in rows] == ["InstrumentStatus"]


async def test_a_missing_extra_is_an_import_error_naming_it() -> None:
    def loader(name: str) -> Any:
        raise ImportError("this adapter needs the `reference` extra: pip install 'market-ports[reference]'")

    with pytest.raises(ImportError, match="reference"):
        await _fetch(loader, ["AAA"])  # type: ignore[arg-type]


def test_the_module_provider_serves_instruments_only() -> None:
    assert set(FINANCEDATABASE.has) == {Capability.INSTRUMENTS}
    assert FINANCEDATABASE.name == "financedatabase"
