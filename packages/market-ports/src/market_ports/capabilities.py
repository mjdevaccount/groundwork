"""What a provider can be asked for. A `Provider` maps each capability it serves to one `Fetcher`."""

from __future__ import annotations

from enum import StrEnum

__all__ = ["Capability"]


class Capability(StrEnum):
    """One kind of market data, and the row type its fetcher returns.

    Members:
        QUOTES: `Quote` rows (and, when the fetcher streams, `Quote` and `Trade` updates).
        BARS_DAILY: session `Bar` rows, plus one `InstrumentStatus` row for each symbol that
            produced no bars when the vendor says why.
        BARS_INTRADAY: intraday `Bar` rows, with the same `InstrumentStatus` companion.
        CORPORATE_ACTIONS: `CorporateAction` rows (dividends, splits, capital gains).
        OPTION_EXPIRATIONS: `Expiration` rows for an underlying.
        OPTION_CHAIN: one `ChainSnapshot` per underlying and expiry.
        INSTRUMENTS: `Instrument` definitions.
        SERIES: `Observation` rows of a reference series.
        SERIES_VINTAGES: `SeriesVintage` rows: the dates a series' values were published or revised.
        RELEASE_DATES: `ReleaseDate` rows: the dates a statistical release is (or was) published,
            scheduled ones included.
        INDEX_WEIGHTS: `FundHolding` rows of a fund's or index's published constituents and weights.
        ECON_CALENDAR: `CalendarEvent` rows of scheduled releases.
        FUNDAMENTALS: one `Fundamentals` snapshot per symbol (valuation, range, yield, float), plus
            an `InstrumentStatus` for a symbol the vendor says it does not know.
        EARNINGS: `EarningsEvent` rows (scheduled and reported), plus an `InstrumentStatus` for a
            symbol that produced none when the vendor says why.
        RATE_PROBABILITIES: `RateDistribution` rows: a market-implied probability distribution of
            a short-term rate over a future reference window, one row per observation date and
            window.

    Every capability with a row in `market_ports.queries.QUERY_FOR` takes that one query model, so
    any providers serving it can sit in one `FallbackChain` and answer the same parameters.
    """

    QUOTES = "quotes"
    BARS_DAILY = "bars_daily"
    BARS_INTRADAY = "bars_intraday"
    CORPORATE_ACTIONS = "corporate_actions"
    OPTION_EXPIRATIONS = "option_expirations"
    OPTION_CHAIN = "option_chain"
    INSTRUMENTS = "instruments"
    SERIES = "series"
    SERIES_VINTAGES = "series_vintages"
    RELEASE_DATES = "release_dates"
    INDEX_WEIGHTS = "index_weights"
    ECON_CALENDAR = "econ_calendar"
    FUNDAMENTALS = "fundamentals"
    EARNINGS = "earnings"
    RATE_PROBABILITIES = "rate_probabilities"
