"""Every adapter against its recorded vendor answers, through the contract kit.

Each `cases/*.json` payload is what the adapter's own `extract` returned from the live vendor (no
credential is part of any payload); the `drift:` cases change one thing in a recorded payload and
expect the contract violation it must raise, and the `boundary:` cases pin both ends of the
half-open range (a row at `start` is in, a row at `end` is out). Re-record by running each fetcher's `extract` live and
reviewing the `expect` rows by hand.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from market_ports import Capability, Fetcher
from market_ports.adapters import atlantafed, cboe, financedatabase, forexfactory, fred, ssga, tradier, yahoo
from market_ports.testing import ContractCase, check_case, load_cases

HERE = Path(__file__).parent
#: yfinance with `auto_adjust=True`: its own basis, so its own recorded case.
ADJUSTED = yahoo.yfinance_provider(auto_adjust=True)

#: (case file, the fetcher that must honour it, how many cases it holds)
SUITES: list[tuple[str, Fetcher[Any, Any], int]] = [
    ("yahoo/cases/daily.json", yahoo.YFINANCE.fetcher(Capability.BARS_DAILY), 9),
    ("yahoo/cases/daily_adjusted.json", ADJUSTED.fetcher(Capability.BARS_DAILY), 1),
    ("yahoo/cases/intraday.json", yahoo.YFINANCE.fetcher(Capability.BARS_INTRADAY), 1),
    ("yahoo/cases/actions.json", yahoo.YFINANCE.fetcher(Capability.CORPORATE_ACTIONS), 3),
    ("yahoo/cases/fundamentals.json", yahoo.YFINANCE.fetcher(Capability.FUNDAMENTALS), 6),
    ("yahoo/cases/earnings.json", yahoo.YFINANCE.fetcher(Capability.EARNINGS), 5),
    ("fred/cases/observations.json", fred.FRED.fetcher(Capability.SERIES), 5),
    ("fred/cases/vintages.json", fred.FRED.fetcher(Capability.SERIES_VINTAGES), 1),
    ("fred/cases/release_dates.json", fred.FRED.fetcher(Capability.RELEASE_DATES), 3),
    ("fred/cases/graph.json", fred.FRED_GRAPH.fetcher(Capability.SERIES), 3),
    ("cboe/cases/history.json", cboe.CBOE.fetcher(Capability.BARS_DAILY), 5),
    ("ssga/cases/holdings.json", ssga.SSGA.fetcher(Capability.INDEX_WEIGHTS), 6),
    ("forexfactory/cases/calendar.json", forexfactory.FOREXFACTORY.fetcher(Capability.ECON_CALENDAR), 3),
    ("atlantafed/cases/rates.json", atlantafed.ATLANTAFED.fetcher(Capability.RATE_PROBABILITIES), 7),
    ("financedatabase/cases/instruments.json", financedatabase.FINANCEDATABASE.fetcher(Capability.INSTRUMENTS), 4),
    ("tradier/cases/quotes.json", tradier.TRADIER.fetcher(Capability.QUOTES), 7),
    ("tradier/cases/expirations.json", tradier.TRADIER.fetcher(Capability.OPTION_EXPIRATIONS), 4),
    ("tradier/cases/chain.json", tradier.TRADIER.fetcher(Capability.OPTION_CHAIN), 8),
    ("tradier/cases/history.json", tradier.TRADIER.fetcher(Capability.BARS_DAILY), 6),
    ("tradier/cases/timesales.json", tradier.TRADIER.fetcher(Capability.BARS_INTRADAY), 6),
]

CASES = [
    pytest.param(fetcher, case, id=f"{path.split('/')[0]}: {case.name}")
    for path, fetcher, _ in SUITES
    for case in load_cases(HERE / path)
]


@pytest.mark.parametrize(("fetcher", "case"), CASES)
def test_recorded_case(fetcher: Fetcher[Any, Any], case: ContractCase) -> None:
    check_case(fetcher, case)


@pytest.mark.parametrize(("path", "count"), [(p, n) for p, _, n in SUITES])
def test_no_case_file_shrinks_silently(path: str, count: int) -> None:
    assert len(load_cases(HERE / path)) == count


def test_every_registered_capability_has_recorded_cases() -> None:
    covered = {id(f) for _, f, _ in SUITES}
    providers = (
        yahoo.YFINANCE,
        fred.FRED,
        fred.FRED_GRAPH,
        cboe.CBOE,
        ssga.SSGA,
        forexfactory.FOREXFACTORY,
        atlantafed.ATLANTAFED,
        financedatabase.FINANCEDATABASE,
        tradier.TRADIER,
    )
    for p in providers:
        for cap in p.has:
            assert id(p.fetcher(cap)) in covered, f"{p.name} {cap} has no recorded cases"
