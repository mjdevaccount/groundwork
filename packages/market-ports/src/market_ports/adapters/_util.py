"""Small helpers every adapter shares: exact decimals, session timestamps, contract failures."""

from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal, InvalidOperation
from importlib import import_module
from typing import Any

from pydantic import ValidationError
from pydantic_core import PydanticCustomError

__all__ = ["dec", "drift", "refuse", "require_extra", "session_start"]


def dec(value: Any) -> Decimal | None:
    """A vendor number as an exact `Decimal`; None for a blank, NaN or infinity.

    A binary float becomes the shortest decimal that round-trips it (`repr`), so `210.79` stays
    `210.79` rather than its 50-digit binary expansion. Numpy scalars are unwrapped first.

    Raises:
        pydantic.ValidationError: `value` is not a number (a vendor marker like `ND`): vendor
            drift, which `Fetcher.transform_checked` reports as a `ContractViolation`.
    """
    if value is None or isinstance(value, bool):
        return None
    item = getattr(value, "item", None)
    if callable(item) and not isinstance(value, Decimal):
        value = item()
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        out = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise drift((), f"not a number: {str(value)[:40]!r}") from None
    return out if out.is_finite() else None


def session_start(day: dt.date) -> dt.datetime:
    """The `ts_event` every adapter here stamps on a session bar: 00:00 UTC of the session date.

    A daily file names a date, not an instant; one timezone-free convention keeps a session bar
    from two vendors on one `ts_event`. Key session bars on `trade_date`.
    """
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)


def drift(loc: tuple[str | int, ...], message: str) -> ValidationError:
    """A `ValidationError` for a payload shape a model cannot express.

    A missing header row, a column absent from every row. `Fetcher.transform_checked` turns it
    into `ContractViolation`.
    """
    return ValidationError.from_exception_data(
        "vendor payload",
        [{"type": PydanticCustomError("vendor_drift", message), "loc": loc, "input": None}],
    )


def refuse(model: str, loc: tuple[str | int, ...], message: str, value: Any) -> ValidationError:
    """A `ValidationError` for a common query this provider cannot answer (reason QUERY in a chain).

    A daily-only file asked for minute bars, a latest-only source asked for a vintage: the query
    is well-formed but not one this fetcher serves, so it is refused before any request.
    """
    return ValidationError.from_exception_data(
        model, [{"type": PydanticCustomError("not_served", message), "loc": loc, "input": value}]
    )


def require_extra(module: str, extra: str) -> Any:
    """Import a vendor library an extra installs.

    A first import runs the library's whole module tree (seconds for yfinance and pandas), so an
    async caller must not make the FIRST call on its event loop; the yfinance adapter imports
    off the loop (`yahoo.session.import_vendor`) and after that this is a dict lookup.

    Raises:
        ImportError: the extra is not installed; the message names it.
    """
    try:
        return import_module(module)
    except ImportError as exc:
        raise ImportError(f"this adapter needs the `{extra}` extra: pip install 'market-ports[{extra}]'") from exc
