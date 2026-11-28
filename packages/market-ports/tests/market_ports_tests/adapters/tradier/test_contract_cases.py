"""Every Tradier fetcher's recorded cases, run by the contract kit."""

from __future__ import annotations

from pathlib import Path

import pytest

from market_ports.adapters.tradier import (
    TradierChain,
    TradierExpirations,
    TradierHistory,
    TradierQuotes,
    TradierTimesales,
)
from market_ports.testing import check_cases, load_cases

CASES = Path(__file__).parent / "cases"


@pytest.mark.parametrize(
    ("fetcher", "file"),
    [
        (TradierQuotes(), "quotes.json"),
        (TradierExpirations(), "expirations.json"),
        (TradierChain(), "chain.json"),
        (TradierHistory(), "history.json"),
        (TradierTimesales(), "timesales.json"),
    ],
    ids=["quotes", "expirations", "chain", "history", "timesales"],
)
def test_recorded_cases(fetcher: object, file: str) -> None:
    assert check_cases(fetcher, load_cases(CASES / file)) >= 4  # type: ignore[arg-type]


def test_no_fixture_carries_a_credential() -> None:
    for path in [*CASES.glob("*.json"), *(CASES.parent / "wire").glob("*.json")]:
        text = path.read_text().lower()
        assert "bearer" not in text and "authorization" not in text and "token" not in text, path.name
