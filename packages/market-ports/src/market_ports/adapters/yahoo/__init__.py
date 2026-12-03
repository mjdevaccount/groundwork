"""yfinance adapter: bars, corporate actions, fundamentals, earnings, and why a symbol has no data.

Roster plugin `yfinance` registers `YFINANCE` (provider name `yfinance`, split-adjusted OHLC with
Yahoo's adjusted close in `adj_close`). Needs the `yfinance` extra at fetch time; importing this
package does not.

    yf = yfinance_provider(auto_adjust=True).bind(budget=shared_budget)   # basis SPLIT_DIV
    rows = await yf.fetch(Capability.BARS_DAILY, BarsQuery.daily(["VIX", "ABC"], start, end).model_dump())

The price basis is a BIND-TIME choice (`auto_adjust`), so every bar a provider serves has the
same basis and a fallback chain can check it. Rows per symbol: its `Bar`s inside the half-open
`[start, end)`, and, when it produced none, one `InstrumentStatus` (`no_data` or `not_found`)
saying why — only after Yahoo was seen answering. A fetch Yahoo never answered raises
`Unverified`; a fallback chain reads it as blind, never as empty.

Fundamentals (`Ticker.info`) and earnings (`get_earnings_dates`) are `reference.py`; the quote
stream (Yahoo's public socket, `AsyncWebSocket`) is `stream.py`; yfinance's timezone cache, made
seedable so a fresh process need not re-probe every symbol's zone, is `tzcache.py`.

The default budget is 60 requests a minute and 1500 an hour (Yahoo publishes no quota; these sit
under where it starts refusing), counted per REAL request yfinance sends, not per symbol.
"""

from __future__ import annotations

from typing import Any

from pyrate_limiter import Duration, Rate

from market_ports.adapters.yahoo.aliases import YAHOO_ALIASES, from_yahoo, to_yahoo
from market_ports.adapters.yahoo.fetchers import Options, TickerFactory, YahooActions, YahooBars
from market_ports.adapters.yahoo.query import (
    INTERVALS,
    INTRADAY_REACH,
    MAX_1M_SPAN,
    MAX_START,
    PERIODS,
    interval_seconds,
    period_span,
)
from market_ports.adapters.yahoo.reference import YahooEarnings, YahooFundamentals
from market_ports.capabilities import Capability
from market_ports.provider import Provider
from market_ports.registry import hookimpl

__all__ = [
    "INTERVALS",
    "INTRADAY_REACH",
    "MAX_1M_SPAN",
    "MAX_START",
    "PERIODS",
    "YAHOO_ALIASES",
    "YFINANCE",
    "Options",
    "TickerFactory",
    "YahooActions",
    "YahooBars",
    "YahooEarnings",
    "YahooFundamentals",
    "from_yahoo",
    "interval_seconds",
    "period_span",
    "register_providers",
    "to_yahoo",
    "yfinance_provider",
]

#: Yahoo's tolerated pace, as a default per-process budget.
RATES = (Rate(60, Duration.MINUTE), Rate(1500, Duration.HOUR))


def yfinance_provider(
    *,
    auto_adjust: bool = False,
    repair: bool = False,
    rounding: bool = False,
    prepost: bool = False,
    timeout_s: float = 20.0,
    proxy: str | None = None,
    session: Any = None,
    ticker: TickerFactory | None = None,
) -> Provider:
    """A yfinance `Provider` with its price basis and vendor knobs fixed.

    Args:
        auto_adjust: dividend- and split-adjusted OHLC (`SPLIT_DIV`); default split-only (`SPLIT`).
        repair: let yfinance reconstruct bars it judges bad (extra requests; needs scipy).
        rounding: round prices to the instrument's `priceHint`.
        prepost: include pre- and post-market intraday bars.
        timeout_s: per-request timeout.
        proxy: send every request through this proxy URL.
        session: the session yfinance sends through (default: a metered curl_cffi session). One
            that is not the adapter's own is not observed, so an empty answer is `Unverified`.
        ticker: replaces `yfinance.Ticker` (tests).
    """
    options = Options(
        auto_adjust=auto_adjust, repair=repair, rounding=rounding, prepost=prepost, timeout_s=timeout_s, proxy=proxy
    )
    return Provider(
        name="yfinance",
        has={
            Capability.BARS_DAILY: YahooBars(options, daily=True, ticker=ticker, session=session),
            Capability.BARS_INTRADAY: YahooBars(options, daily=False, ticker=ticker, session=session),
            Capability.CORPORATE_ACTIONS: YahooActions(options, ticker=ticker, session=session),
            Capability.FUNDAMENTALS: YahooFundamentals(ticker=ticker, session=session, proxy=proxy),
            Capability.EARNINGS: YahooEarnings(ticker=ticker, session=session, proxy=proxy),
        },
        rates=RATES,
        description=f"Yahoo Finance through yfinance: bars ({options.basis.value}), corporate actions, fundamentals, earnings",
    )


#: The registered provider: split-adjusted, no repair, unrounded.
YFINANCE: Provider = yfinance_provider()


@hookimpl
def register_providers(register: Any) -> None:
    """Register `YFINANCE`."""
    register(YFINANCE)
