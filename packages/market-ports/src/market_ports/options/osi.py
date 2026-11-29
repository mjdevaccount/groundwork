"""The OSI option symbol (OCC Options Symbology Initiative): encode and decode, exact.

An OSI symbol is the root, the expiration as `YYMMDD`, the right (`C` or `P`) and the strike
times 1000 as 8 digits: `ABC260717C00150000` is the ABC 17 Jul 2026 150 call. The OCC's own
form pads the root to 6 characters with spaces (`ABC   260717C00150000`, 21 characters); vendors
send the compact form. `decode` reads both; `encode` writes the compact form and `OsiSymbol.padded`
the OCC one.

The strike is a `Decimal`, read and written exactly: a strike that is not a whole number of
thousandths, or that does not fit 8 digits, is refused rather than rounded, because a symbol
built from a rounded strike names a different contract. A float strike is read through its
shortest repr (`150.5` is `Decimal("150.5")`), never its binary value.

Library checked: none of this package's dependencies carries the codec, and a consumer had grown
one decoder and five encoder copies of it by hand; it is a fixed-width format, written once here.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

from market_ports.models import OptionRight

__all__ = ["OsiSymbol", "decode", "encode", "parse"]

_ROOT = r"[A-Z][A-Z0-9]{0,5}"
_COMPACT = re.compile(rf"^(?P<root>{_ROOT})(?P<ymd>\d{{6}})(?P<right>[CP])(?P<strike>\d{{8}})$")
_THOUSANDTH = Decimal("0.001")
_MAX_STRIKE = Decimal("99999.999")
_ROOT_RE = re.compile(rf"^{_ROOT}$")
#: The OCC form's fixed width: a 6-character root field, then 15 characters.
_PADDED = 21


class OsiSymbol(NamedTuple):
    """One decoded OSI symbol.

    Attributes:
        root: the option root (1-6 characters, a letter first).
        expiry: the expiration date.
        right: call or put.
        strike: the strike, exact.
    """

    root: str
    expiry: dt.date
    right: OptionRight
    strike: Decimal

    def __str__(self) -> str:
        return encode(self.root, self.expiry, self.right, self.strike)

    def padded(self) -> str:
        """The OCC's 21-character form: the root padded to 6 characters with spaces."""
        return f"{self.root:<6}{str(self)[len(self.root) :]}"


def _strike(value: Decimal | int | float | str) -> Decimal:
    try:
        strike = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"not a strike: {value!r}") from exc
    if not strike.is_finite() or strike <= 0 or strike > _MAX_STRIKE:
        raise ValueError(f"a strike must be in (0, {_MAX_STRIKE}]: {value!r}")
    if strike != strike.quantize(_THOUSANDTH):
        raise ValueError(f"a strike is a whole number of thousandths: {value!r}")
    return strike


def encode(root: str, expiry: dt.date, right: OptionRight | str, strike: Decimal | int | float | str) -> str:
    """The compact OSI symbol for one contract.

    `root` is upper-cased; `right` is an `OptionRight` or `C`/`P` (either case).

    Raises:
        ValueError: a root that is not 1-6 characters (letter first), a right that is not C or P,
            or a strike that is not positive, not a whole number of thousandths, or over 99999.999.
    """
    root_u = root.strip().upper()
    if not _ROOT_RE.match(root_u):
        raise ValueError(f"not an option root: {root!r}")
    side = OptionRight(right.upper() if isinstance(right, str) else right)
    mils = int(_strike(strike) * 1000)
    return f"{root_u}{expiry:%y%m%d}{side.value}{mils:08d}"


def decode(symbol: str) -> OsiSymbol:
    """Read an OSI symbol, compact or OCC-padded.

    Raises:
        ValueError: not an OSI symbol, or its date is not a calendar date.
    """
    s = symbol.strip()
    if len(s) == _PADDED and " " in s[:6]:
        s = s[:6].rstrip() + s[6:]
    m = _COMPACT.match(s)
    if m is None:
        raise ValueError(f"not an OSI symbol: {symbol[:32]!r}")
    try:
        expiry = dt.datetime.strptime(m["ymd"], "%y%m%d").date()  # noqa: DTZ007 - a date, no clock
    except ValueError as exc:
        raise ValueError(f"not an OSI symbol, no such date: {symbol[:32]!r}") from exc
    strike = Decimal(int(m["strike"])) / 1000
    if strike == 0:
        raise ValueError(f"an OSI symbol with a zero strike: {symbol[:32]!r}")
    return OsiSymbol(m["root"], expiry, OptionRight(m["right"]), strike)


def parse(symbol: str | None) -> OsiSymbol | None:
    """`decode`, with None for anything that is not an OSI symbol (a filter over a tape)."""
    if not symbol:
        return None
    try:
        return decode(symbol)
    except ValueError:
        return None
