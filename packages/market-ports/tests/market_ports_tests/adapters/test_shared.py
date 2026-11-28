"""What the adapters share: exact decimals, the extra check, and registration through entry points."""

from __future__ import annotations

import math
from decimal import Decimal

import numpy as np
import pytest

from market_ports.adapters._util import dec, require_extra
from market_ports.registry import PIN_ENV, load_registry


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        (210.79, Decimal("210.79")),
        (np.float32(1.5), Decimal("1.5")),
        (np.int64(7), Decimal(7)),
        (" 4.80 ", Decimal("4.80")),
        (Decimal("1.0"), Decimal("1.0")),
        (math.nan, None),
        (math.inf, None),
        (Decimal("NaN"), None),
        ("", None),
        (None, None),
        (True, None),
    ],
)
def test_dec(raw: object, value: Decimal | None) -> None:
    assert dec(raw) == value


def test_dec_refuses_text_that_is_not_a_number() -> None:
    with pytest.raises(ValueError, match="not a number: 'n/a'"):
        dec("n/a")


def test_require_extra_names_the_extra() -> None:
    assert require_extra("json", "x").__name__ == "json"
    with pytest.raises(ImportError, match=r"needs the `ssga` extra: pip install 'market-ports\[ssga\]'"):
        require_extra("market_ports_no_such_vendor_lib", "ssga")


def test_every_adapter_registers_through_its_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PIN_ENV, raising=False)
    r = load_registry()
    assert {"yfinance", "fred", "cboe", "ssga", "forexfactory"} <= set(r.plugins)
    assert {"yfinance", "fred", "fred_graph", "cboe", "ssga", "forexfactory"} <= set(r.providers)
