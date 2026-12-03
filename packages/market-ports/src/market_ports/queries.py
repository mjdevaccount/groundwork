"""One query model per capability: what every provider serving it accepts, and nothing else.

A `FallbackChain` sends the same parameters to every tier, so a capability's query cannot be
vendor-shaped: `Provider` refuses (`ProviderMisconfigured`) a fetcher whose `query_model` is not
`QUERY_FOR[capability]`. Vendor knobs that change what the rows MEAN (yfinance's price
adjustment, FRED's units, Tradier's session filter) are fixed when the provider is built, so each
tier's basis is stated once, at wiring time.

Every range is HALF-OPEN, `[start, end)`, whatever the vendor's own convention; each adapter
converts at its edge and filters to it.

- `BarsQuery`: `start` and `end` are aware instants. A bar is inside when `start <= ts_event <
  end`; a session bar's `ts_event` is midnight UTC of its session date, so a range from Monday
  00:00Z to Thursday 00:00Z is the sessions of Monday, Tuesday and Wednesday.
- The date queries (`SeriesQuery`, `ActionsQuery`, ...): `start <= date < end`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, ClassVar, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from market_ports.capabilities import Capability

__all__ = [
    "DAILY",
    "QUERY_FOR",
    "ActionsQuery",
    "BarsQuery",
    "CalendarQuery",
    "ChainQuery",
    "EarningsQuery",
    "ExpirationsQuery",
    "FundamentalsQuery",
    "InstrumentsQuery",
    "QuotesQuery",
    "RateProbabilitiesQuery",
    "ReleaseDatesQuery",
    "SeriesId",
    "SeriesQuery",
    "Symbol",
    "VintagesQuery",
    "WeightsQuery",
]

#: `BarsQuery.interval_s` of a session (daily) bar.
DAILY = 86_400

#: A canonical symbol: stripped, upper-cased, one token (letters, digits and `. - / _ ^ $ : =`).
Symbol = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9^$][A-Za-z0-9.\-/_^$:=]{0,39}$"),
]
#: A reference-series identifier: stripped, upper-cased, one token.
SeriesId = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9_.\-]{1,40}$")]


class _Query(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)


class _Symbols(_Query):
    symbols: tuple[Symbol, ...] = Field(min_length=1, max_length=500)

    @field_validator("symbols")
    @classmethod
    def _dedupe(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(v))


class _DateRange(_Query):
    start: dt.date
    end: dt.date

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("`end` must be after `start` (the range is [start, end))")
        return self

    def contains(self, day: dt.date) -> bool:
        """Whether `day` is inside `[start, end)`."""
        return self.start <= day < self.end


class QuotesQuery(_Symbols):
    """`QUOTES`: the latest quote for each symbol.

    Attributes:
        symbols: canonical symbols (equities, indexes, ETFs or OSI option symbols).
    """


class InstrumentsQuery(_Symbols):
    """`INSTRUMENTS`: the definition of each symbol. Attributes as `QuotesQuery`."""


class FundamentalsQuery(_Symbols):
    """`FUNDAMENTALS`: the latest fundamentals snapshot of each symbol. Attributes as `QuotesQuery`."""


class EarningsQuery(_Symbols):
    """`EARNINGS`: earnings events whose date, in the exchange's own zone, is in `[start, end)`.

    Attributes:
        symbols: canonical symbols.
        start: the first event date (inclusive).
        end: the first event date NOT wanted (exclusive); a date after today asks for scheduled events.
    """

    start: dt.date
    end: dt.date

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("`end` must be after `start` (the range is [start, end))")
        return self

    def contains(self, day: dt.date) -> bool:
        """Whether an event date is inside `[start, end)`."""
        return self.start <= day < self.end


class BarsQuery(_Symbols):
    """`BARS_DAILY` and `BARS_INTRADAY`: bars of one length with `start <= ts_event < end`.

    Attributes:
        symbols: canonical symbols; each adapter maps them to its vendor's.
        start: the range start, an aware instant (inclusive).
        end: the range end, an aware instant (exclusive).
        interval_s: the bar length in seconds; `DAILY` (86400) for session bars. A provider that
            does not serve the length refuses the query (a `VendorError`, so a chain falls through).
    """

    start: AwareDatetime
    end: AwareDatetime
    interval_s: int = Field(gt=0, le=DAILY)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("`end` must be after `start` (the range is [start, end))")
        if self.interval_s == DAILY and (_midnight(self.start) != self.start or _midnight(self.end) != self.end):
            raise ValueError("a daily range starts and ends at 00:00 UTC (a session bar's ts_event)")
        return self

    @classmethod
    def daily(cls, symbols: tuple[str, ...] | list[str], start: dt.date, end: dt.date) -> BarsQuery:
        """Session bars for the sessions `start <= trade_date < end`."""
        return cls(symbols=tuple(symbols), start=_at_midnight(start), end=_at_midnight(end), interval_s=DAILY)

    @property
    def start_date(self) -> dt.date:
        """The UTC date of `start` (the first session of a daily range)."""
        return self.start.astimezone(dt.UTC).date()

    @property
    def end_date(self) -> dt.date:
        """The UTC date of `end` (the first session NOT wanted, for a daily range)."""
        return self.end.astimezone(dt.UTC).date()

    def contains(self, ts_event: dt.datetime) -> bool:
        """Whether a bar's `ts_event` is inside `[start, end)`."""
        return self.start <= ts_event < self.end


def _at_midnight(day: dt.date) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)


def _midnight(ts: dt.datetime) -> dt.datetime:
    return _at_midnight(ts.astimezone(dt.UTC).date())


class ActionsQuery(_Symbols):
    """`CORPORATE_ACTIONS`: dividends, splits and capital gains with `start <= ex_date < end`.

    Attributes:
        symbols: canonical symbols.
        start: the first ex-date (inclusive).
        end: the first ex-date NOT wanted (exclusive).
    """

    start: dt.date
    end: dt.date

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("`end` must be after `start` (the range is [start, end))")
        return self

    def contains(self, day: dt.date) -> bool:
        """Whether an ex-date is inside `[start, end)`."""
        return self.start <= day < self.end


class ExpirationsQuery(_Query):
    """`OPTION_EXPIRATIONS`: the listed expirations of one underlying.

    Attributes:
        symbol: the underlying's symbol.
    """

    symbol: Symbol


class ChainQuery(_Query):
    """`OPTION_CHAIN`: one underlying's chain for one expiration.

    Attributes:
        symbol: the underlying's symbol.
        expiration: the expiration; None = the nearest one the vendor lists.
    """

    symbol: Symbol
    expiration: dt.date | None = None


class SeriesQuery(_DateRange):
    """`SERIES`: observations with `start <= obs_date < end` of one or more reference series.

    Attributes:
        series_ids: the series identifiers.
        start: first observation date (inclusive).
        end: first observation date NOT wanted (exclusive).
        as_of: the values as they were published on this date (one vintage); None = the latest.
            A provider that keeps no vintages refuses a non-None `as_of`.
    """

    series_ids: tuple[SeriesId, ...] = Field(min_length=1, max_length=100)
    as_of: dt.date | None = None

    @field_validator("series_ids")
    @classmethod
    def _dedupe(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(v))


class VintagesQuery(_DateRange):
    """`SERIES_VINTAGES`: the dates a series' values changed, `start <= vintage_date < end`.

    Attributes:
        series_ids: the series identifiers.
        start: first vintage date (inclusive).
        end: first vintage date NOT wanted (exclusive).
    """

    series_ids: tuple[SeriesId, ...] = Field(min_length=1, max_length=100)


class ReleaseDatesQuery(_DateRange):
    """`RELEASE_DATES`: the publication dates of one or more releases, `start <= release_date < end`.

    A release is a vendor's scheduled publication (a statistics agency's monthly report), named by
    the vendor's identifier. A range reaching past today asks for the published schedule.

    Attributes:
        release_ids: the vendor's release identifiers.
        start: first release date (inclusive).
        end: first release date NOT wanted (exclusive).
    """

    release_ids: tuple[SeriesId, ...] = Field(min_length=1, max_length=100)

    @field_validator("release_ids")
    @classmethod
    def _dedupe(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(v))


class WeightsQuery(_Query):
    """`INDEX_WEIGHTS`: the latest published holdings of one fund.

    Attributes:
        fund: the fund's ticker.
    """

    fund: Symbol


class CalendarQuery(_DateRange):
    """`ECON_CALENDAR`: scheduled events whose UTC date is in `[start, end)`.

    A provider that publishes only a window (this week) returns what it has inside the range.
    """

    def contains_instant(self, ts: dt.datetime) -> bool:
        """Whether an event instant's UTC date is inside `[start, end)`."""
        return self.contains(ts.astimezone(dt.UTC).date())


class RateProbabilitiesQuery(_DateRange):
    """`RATE_PROBABILITIES`: the distributions observed on a date in `[start, end)`.

    Every reference window the vendor published on those dates is returned; choosing windows is
    the consumer's call.
    """


#: The query model each capability takes, total over `Capability`. `Provider` refuses any other.
QUERY_FOR: Mapping[Capability, type[BaseModel]] = MappingProxyType(
    {
        Capability.QUOTES: QuotesQuery,
        Capability.BARS_DAILY: BarsQuery,
        Capability.BARS_INTRADAY: BarsQuery,
        Capability.CORPORATE_ACTIONS: ActionsQuery,
        Capability.OPTION_EXPIRATIONS: ExpirationsQuery,
        Capability.OPTION_CHAIN: ChainQuery,
        Capability.INSTRUMENTS: InstrumentsQuery,
        Capability.SERIES: SeriesQuery,
        Capability.SERIES_VINTAGES: VintagesQuery,
        Capability.RELEASE_DATES: ReleaseDatesQuery,
        Capability.INDEX_WEIGHTS: WeightsQuery,
        Capability.ECON_CALENDAR: CalendarQuery,
        Capability.FUNDAMENTALS: FundamentalsQuery,
        Capability.EARNINGS: EarningsQuery,
        Capability.RATE_PROBABILITIES: RateProbabilitiesQuery,
    }
)
