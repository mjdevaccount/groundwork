"""Canonical symbol <-> Yahoo symbol: the ONE alias map.

Yahoo prefixes index symbols with `^` and writes a share class with a dash. A consumer keeps its
own canonical spelling (`VIX`, `BRK.B`); the adapter fetches under the Yahoo name and returns rows
under the canonical one, with the Yahoo name as `vendor_symbol`.

There is no rule for share classes: `BRK.B` -> `BRK-B` looks general, but `VOD.L` (London) and
`6324.T` (Tokyo) are Yahoo's own exchange suffixes and must pass through unchanged. Every alias is
listed. A symbol not in the map is sent as written.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

__all__ = ["YAHOO_ALIASES", "from_yahoo", "to_yahoo"]

#: canonical -> Yahoo.
YAHOO_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        # Cboe volatility indexes.
        "VIX": "^VIX",
        "VIX1D": "^VIX1D",
        "VIX9D": "^VIX9D",
        "VIX3M": "^VIX3M",
        "VVIX": "^VVIX",
        # Cash equity indexes.
        "SPX": "^GSPC",
        "NDX": "^NDX",
        "RUT": "^RUT",
        "DJI": "^DJI",
        # Treasury yield indexes (quoted x10: 45.6 is 4.56%).
        "TNX": "^TNX",
        "TYX": "^TYX",
        "FVX": "^FVX",
        "IRX": "^IRX",
        # Share classes.
        "BRK.B": "BRK-B",
        "BF.B": "BF-B",
    }
)

_REVERSE: Mapping[str, str] = MappingProxyType({v: k for k, v in YAHOO_ALIASES.items()})


def to_yahoo(symbol: str) -> str:
    """The Yahoo symbol for a canonical one (stripped, upper-cased; unmapped passes through)."""
    s = symbol.strip().upper()
    return YAHOO_ALIASES.get(s, s)


def from_yahoo(vendor_symbol: str) -> str:
    """The canonical symbol for a Yahoo one (unmapped passes through)."""
    s = vendor_symbol.strip().upper()
    return _REVERSE.get(s, s)
