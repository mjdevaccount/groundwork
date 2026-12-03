"""FinanceDatabase adapter: what a symbol IS, from a static reference database (`INSTRUMENTS`).

FinanceDatabase (the `financedatabase` package, the `reference` extra) is a keyless, offline-first
reference set of about 280,000 instruments in six asset classes: equities, ETFs, indices, funds,
currencies and cryptos. Each class is a compressed file the library downloads from its GitHub
repository on first use and keeps as Parquet in its own cache directory (`FINANCEDATABASE_CACHE_DIR`,
else the platform cache), checking it for changes at most once a day. The library does its own
HTTP (`requests`), so this provider's `FetchContext` client, budget and redirect fence are unused.

A symbol is looked up in `CLASSES` order and the FIRST class that lists it answers; inside one
class a symbol listed twice answers with its first row. A symbol no class lists is an
`InstrumentStatus` `not_found`, never an empty success, and is only reported once every class was
searched: a class that failed to load is a `VendorError`, so "unknown" always means "looked
everywhere". Delisted rows are excluded (the library's default). The library retired its funds
class in October 2026 (its data stays, no longer updated) and says so with a `FutureWarning` on
load; the adapter lets that warning through rather than hide a vendor's own notice.

Loading is the expensive part (a few seconds and about 130 MB for all six classes as Polars
frames, measured on financedatabase 2.5.2). It happens once per `FinanceDatabaseInstruments`
instance, off the event loop, under a lock, and only the columns `COLUMNS` names are kept; a
lookup after that is one vectorised filter per class. `FINANCEDATABASE`, the module's provider,
holds one such instance, so a process that shares it pays the load once.

Library checked: financedatabase itself (`<Class>().select(as_pandas=False)`, its public API). Its
`search` is a substring match over every column, not an exact symbol lookup, so it is not used.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import PackageNotFoundError, version
from typing import Any, ClassVar, override

from pydantic import BaseModel, ConfigDict

from market_ports.adapters._util import drift, require_extra
from market_ports.capabilities import Capability
from market_ports.errors import VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.http import FetchContext
from market_ports.models import AssetClass, Instrument, InstrumentState, InstrumentStatus, Row
from market_ports.provider import Provider
from market_ports.queries import InstrumentsQuery
from market_ports.registry import hookimpl

__all__ = [
    "CLASSES",
    "COLUMNS",
    "FINANCEDATABASE",
    "FinanceDatabaseInstruments",
    "financedatabase_provider",
    "register_providers",
]

#: The library's class name, the payload's key for it and the `AssetClass` it answers with, in
#: lookup order: the first class that lists a symbol wins.
CLASSES: tuple[tuple[str, str, AssetClass], ...] = (
    ("Equities", "equities", AssetClass.EQUITY),
    ("ETFs", "etfs", AssetClass.ETF),
    ("Indices", "indices", AssetClass.INDEX),
    ("Funds", "funds", AssetClass.FUND),
    ("Currencies", "currencies", AssetClass.FX),
    ("Cryptos", "cryptos", AssetClass.CRYPTO),
)
_ASSET = {key: asset for _, key, asset in CLASSES}

#: The vendor column -> `Instrument` field. Every class's first column is its symbol; a column a
#: class does not publish is None on its rows.
COLUMNS: Mapping[str, str] = {
    "name": "description",
    "exchange": "exchange",
    "currency": "currency",
    "country": "country",
    "state": "state",
    "city": "city",
    "sector": "sector",
    "industry_group": "industry_group",
    "industry": "industry",
    "category_group": "category_group",
    "category": "category",
    "family": "family",
    "market": "market",
    "market_cap": "market_cap_class",
    "isin": "isin",
    "website": "website",
    "summary": "summary",
}
_SYMBOL = "symbol"

#: A frame loader: the library's class name -> that class's rows as a Polars frame (symbol first).
Loader = Callable[[str], Any]


def _library_loader(name: str) -> Any:
    fd = require_extra("financedatabase", "reference")
    return getattr(fd, name)().select(as_pandas=False)


def _text(value: Any) -> str | None:
    """A cell as text: stripped, and None for a blank or the library's spelled-out missing marks."""
    if value is None:
        return None
    s = str(value).strip()
    return None if not s or s.lower() in ("nan", "none") else s


def _library_version() -> str | None:
    try:
        return version("financedatabase")
    except PackageNotFoundError:
        return None


class _Item(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    symbol: str
    asset_class: str | None = None
    row: dict[str, Any] | None = None


class FinanceDatabaseInstruments(Fetcher[InstrumentsQuery, Row]):
    """`INSTRUMENTS` from FinanceDatabase: an `Instrument` per listed symbol, `not_found` otherwise."""

    query_model: ClassVar[type[BaseModel]] = InstrumentsQuery

    def __init__(self, *, loader: Loader | None = None) -> None:
        """`loader` replaces the library (a test seam): class name -> a Polars frame, symbol first."""
        self._loader: Loader = loader or _library_loader
        self._frames: dict[str, Any] | None = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        """Whether every class is in memory (the first fetch loads them)."""
        return self._frames is not None

    def frames(self) -> Mapping[str, Any]:
        """Every class's rows, loaded on the first call and kept. Blocking: call it off the loop.

        Only a complete set is kept: a class that fails to load raises, and the next call retries
        all of them.
        """
        with self._lock:
            if self._frames is None:
                pl = require_extra("polars", "reference")
                frames: dict[str, Any] = {}
                for name, key, _ in CLASSES:
                    frame = self._loader(name)
                    symbol = frame.columns[0]
                    keep = [c for c in COLUMNS if c in frame.columns]
                    frames[key] = frame.select(pl.col(symbol).alias(_SYMBOL), *keep).unique(
                        subset=_SYMBOL, keep="first", maintain_order=True
                    )
                self._frames = frames
            return self._frames

    def lookup(self, symbols: Sequence[str]) -> dict[str, Any]:
        """The payload for `symbols`: each one's first class and row, or no class. Blocking."""
        pl = require_extra("polars", "reference")
        frames = self.frames()
        found: dict[str, tuple[str, dict[str, Any]]] = {}
        for _, key, _ in CLASSES:
            remaining = [s for s in symbols if s not in found]
            if not remaining:
                break
            for row in frames[key].filter(pl.col(_SYMBOL).is_in(remaining)).to_dicts():
                found.setdefault(row.pop(_SYMBOL), (key, row))
        items = [
            {"symbol": s, "asset_class": found[s][0], "row": found[s][1]} if s in found else {"symbol": s}
            for s in symbols
        ]
        return {"library_version": _library_version(), "symbols": items}

    @override
    async def extract(self, query: InstrumentsQuery, ctx: FetchContext) -> Any:
        try:
            return await asyncio.to_thread(self.lookup, query.symbols)
        except ImportError:
            raise
        except Exception as exc:
            raise VendorError(ctx.provider, f"financedatabase could not be read: {type(exc).__name__}: {exc}") from exc

    @override
    def transform(self, query: InstrumentsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        items = data.get("symbols") if isinstance(data, Mapping) else None
        if not isinstance(items, list):
            raise drift(("symbols",), "no symbols list")
        out: list[Row] = []
        for i, raw in enumerate(items):
            item = _Item.model_validate(raw)
            if item.asset_class is None:
                out.append(
                    InstrumentStatus(
                        symbol=item.symbol,
                        vendor_symbol=item.symbol,
                        state=InstrumentState.NOT_FOUND,
                        detail="financedatabase lists it in none of " + ", ".join(k for _, k, _ in CLASSES),
                        source=receipt.source,
                        ts_recv=receipt.received_at,
                    )
                )
                continue
            asset = _ASSET.get(item.asset_class)
            if asset is None:
                raise drift((i, "asset_class"), f"not a FinanceDatabase class: {item.asset_class[:40]!r}")
            row = item.row or {}
            fields = {field: _text(row.get(column)) for column, field in COLUMNS.items()}
            out.append(
                Instrument(
                    symbol=item.symbol,
                    vendor_symbol=item.symbol,
                    asset_class=asset,
                    source=receipt.source,
                    ts_recv=receipt.received_at,
                    **fields,
                )
            )
        return out


def financedatabase_provider(*, loader: Loader | None = None) -> Provider:
    """A FinanceDatabase provider with its own loaded-once cache (`loader`: see the fetcher)."""
    return Provider(
        name="financedatabase",
        has={Capability.INSTRUMENTS: FinanceDatabaseInstruments(loader=loader)},
        description="FinanceDatabase reference definitions (equities, ETFs, indices, funds, FX, crypto), no key",
    )


FINANCEDATABASE = financedatabase_provider()


@hookimpl
def register_providers(register: Any) -> None:
    """Register `FINANCEDATABASE`."""
    register(FINANCEDATABASE)
