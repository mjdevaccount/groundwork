"""The rows every adapter produces: frozen pydantic models that refuse unknown fields.

Invariants (each enforced by the model, not by convention):

- **Prices are `Decimal`.** A vendor's JSON number is kept as written; nothing is rounded through a
  binary float. Ratios with no exact decimal meaning (implied volatility, greeks) are `float`.
- **Unknown is `None`, never `0`.** A field the vendor did not send, or sent as an impossible value,
  is `None`. Zero is a real observation (a zero bid on a far wing, a zero-volume bar).
- **Two clocks.** `ts_event` is when the market event happened (the vendor's timestamp, `None`
  when the vendor gave none); `ts_recv` is when this process received the payload. Both are aware
  datetimes normalised to UTC.
- **Provenance.** `source` names the provider that produced the row; `vendor_symbol` keeps the
  vendor's own identifier beside the normalised `symbol`.
- **`extra="forbid"`.** A row carries exactly its declared fields, so an adapter cannot smuggle
  vendor-specific keys through, and a renamed field fails at construction.
- **Non-finite numbers are refused** (`allow_inf_nan=False`): NaN and infinity are never data.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "Adjustment",
    "AssetClass",
    "Bar",
    "CalendarEvent",
    "ChainSnapshot",
    "CorporateAction",
    "CorporateActionKind",
    "EarningsEvent",
    "Expiration",
    "FundHolding",
    "Fundamentals",
    "Instrument",
    "InstrumentState",
    "InstrumentStatus",
    "Observation",
    "OptionQuote",
    "OptionRight",
    "Quote",
    "RateBucket",
    "RateDistribution",
    "ReleaseDate",
    "Row",
    "SeriesVintage",
    "Trade",
]


def _utc(v: dt.datetime) -> dt.datetime:
    return v.astimezone(dt.UTC)


#: An aware timestamp, normalised to UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]
#: A price or price-like amount, exact as the vendor wrote it.
Price = Decimal
#: A count that cannot be negative (sizes, volumes, open interest).
Count = Annotated[int, Field(ge=0)]


class OptionRight(StrEnum):
    """The right an option grants: `C` (call) or `P` (put)."""

    CALL = "C"
    PUT = "P"


class AssetClass(StrEnum):
    """What kind of instrument a symbol names."""

    EQUITY = "equity"
    ETF = "etf"
    INDEX = "index"
    OPTION = "option"
    FUTURE = "future"
    FX = "fx"
    CRYPTO = "crypto"
    FUND = "fund"
    BOND = "bond"
    OTHER = "other"


class Adjustment(StrEnum):
    """The price basis of a bar's open, high, low and close, as its adapter asserts it.

    Members:
        RAW: as traded.
        SPLIT: split-adjusted; dividends not applied.
        SPLIT_DIV: split- and dividend-adjusted (total-return basis).
    """

    RAW = "raw"
    SPLIT = "split"
    SPLIT_DIV = "split_div"


class Row(BaseModel):
    """Base of every row: frozen, closed to unknown fields, finite numbers only.

    Attributes:
        source: the provider that produced the row (its `Provider.name`).
        ts_recv: when this process received the payload the row came from (UTC).
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True, extra="forbid", allow_inf_nan=False, validate_default=True
    )

    source: str = Field(min_length=1)
    ts_recv: UtcDatetime


class Bar(Row):
    """One OHLCV bar for one symbol and interval.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        interval_s: the bar length in seconds (60 for one minute, 86400 for one session).
        ts_event: the start of the interval (UTC).
        trade_date: the exchange session date, for session bars; None for intraday bars.
        adjustment: the basis of `open` / `high` / `low` / `close` (no default: the adapter states
            it from the vendor's documentation).
        partial: the bar's interval had not ended when the vendor answered (today's session bar
            during trading hours); its close is a last price, not a close.
        open: first price, None when unknown. Likewise `high`, `low`, `close`, `vwap`.
        adj_close: the vendor's dividend- and split-adjusted close, beside a `close` that is not
            dividend-adjusted; None when the vendor sent none (or already adjusted `close` itself).
        volume: shares or contracts traded, None when the vendor did not report it.
        trade_count: number of prints, None when unknown.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    interval_s: int = Field(gt=0)
    ts_event: UtcDatetime
    trade_date: dt.date | None = None
    adjustment: Adjustment
    partial: bool = False
    open: Price | None = None
    high: Price | None = None
    low: Price | None = None
    close: Price | None = None
    adj_close: Price | None = None
    vwap: Price | None = None
    volume: Count | None = None
    trade_count: Count | None = None

    @model_validator(mode="after")
    def _high_not_below_low(self) -> Self:
        if self.high is not None and self.low is not None and self.high < self.low:
            raise ValueError(f"high {self.high} < low {self.low}")
        return self


class Quote(Row):
    """A top-of-book and session summary for one instrument at one moment.

    A streaming update carries only the fields its frame carried; every other field is None.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        bid: best bid, None when unknown. Likewise `ask`, `last`, `open`, `high`, `low`, `close`,
            `prev_close`, `change`.
        bid_size: size at the bid. Likewise `ask_size`, `last_size`.
        change_pct: percent change against `prev_close` as the vendor reported it.
        volume: session volume so far.
        session: the trading session the update belongs to (`pre`, `regular`, `post`,
            `extended`), None when the vendor does not say.
        ts_event: the vendor's time of the last trade, None when it gave none.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    bid: Price | None = None
    ask: Price | None = None
    bid_size: Count | None = None
    ask_size: Count | None = None
    last: Price | None = None
    last_size: Count | None = None
    open: Price | None = None
    high: Price | None = None
    low: Price | None = None
    close: Price | None = None
    prev_close: Price | None = None
    change: Price | None = None
    change_pct: Decimal | None = None
    volume: Count | None = None
    session: str | None = None
    ts_event: UtcDatetime | None = None


class Trade(Row):
    """One print on the tape.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        price: the print price, None when the frame carried none.
        size: the print size.
        bid: the bid prevailing at the print, when the vendor sends it. Likewise `ask`.
        cumulative_volume: session volume including this print.
        sequence: the vendor's sequence number, for de-duplication and ordering.
        condition: the vendor's sale-condition code.
        session: the vendor's trading-session code.
        cancel: the print was cancelled (busted).
        correction: the print corrects an earlier one.
        ts_event: the print time (UTC), None when the vendor gave none.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    price: Price | None = None
    size: Count | None = None
    bid: Price | None = None
    ask: Price | None = None
    cumulative_volume: Count | None = None
    sequence: int | None = None
    condition: str | None = None
    session: str | None = None
    cancel: bool = False
    correction: bool = False
    ts_event: UtcDatetime | None = None


class OptionQuote(Row):
    """One option contract's quote, session summary and vendor greeks.

    Attributes:
        symbol: the contract's OSI symbol (root, yymmdd, right, strike x 1000 in 8 digits).
        vendor_symbol: the vendor's identifier for the contract.
        underlying: the underlying's symbol.
        expiry: the expiration date.
        strike: the strike price.
        right: call or put.
        bid: best bid (a real zero bid is kept). Likewise `ask`, `last`, `open`, `high`, `low`,
            `close`, `prev_close`, `change`.
        mid: `(bid + ask) / 2` when both sides are quoted, else `last`, else None.
        bid_size: size at the bid. Likewise `ask_size`, `last_size`.
        volume: contracts traded this session.
        average_volume: the vendor's average daily volume.
        open_interest: open interest as of the vendor's last update.
        change_pct: percent change as the vendor reported it.
        iv: implied volatility at the mid (a fraction: 0.15 is 15%); None when absent or impossible.
        bid_iv: implied volatility at the bid. Likewise `ask_iv`.
        smoothed_iv: the vendor's smoothed (model) volatility, kept apart from the live `iv`.
        delta: the vendor's delta, None when absent or outside [-1, 1].
        gamma: the vendor's gamma, None when absent or negative. Likewise `vega`.
        theta: the vendor's theta. Likewise `rho`, `phi`.
        greeks_ts: when the vendor last computed the greeks (UTC).
        expiration_type: the vendor's label (standard, weekly, quarterly, ...).
        contract_size: the deliverable multiplier.
        ts_event: the time of the contract's last trade, None when the vendor gave none.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    underlying: str = Field(min_length=1)
    expiry: dt.date
    strike: Price = Field(gt=0)
    right: OptionRight
    bid: Price | None = None
    ask: Price | None = None
    last: Price | None = None
    mid: Price | None = None
    bid_size: Count | None = None
    ask_size: Count | None = None
    last_size: Count | None = None
    volume: Count | None = None
    average_volume: Count | None = None
    open_interest: Count | None = None
    open: Price | None = None
    high: Price | None = None
    low: Price | None = None
    close: Price | None = None
    prev_close: Price | None = None
    change: Price | None = None
    change_pct: Decimal | None = None
    iv: float | None = Field(default=None, gt=0)
    bid_iv: float | None = None
    ask_iv: float | None = None
    smoothed_iv: float | None = None
    delta: float | None = Field(default=None, ge=-1, le=1)
    gamma: float | None = Field(default=None, ge=0)
    theta: float | None = None
    vega: float | None = Field(default=None, ge=0)
    rho: float | None = None
    phi: float | None = None
    greeks_ts: UtcDatetime | None = None
    expiration_type: str | None = None
    contract_size: Count | None = None
    ts_event: UtcDatetime | None = None


class ChainSnapshot(Row):
    """Every contract of one underlying and one expiry, as one fetch saw them.

    Attributes:
        underlying: the underlying's symbol.
        expiry: the expiration every quote shares.
        underlying_price: the underlying's price the snapshot was taken against, when known.
        underlying_price_source: `last` (a trade price) or `prev_close` (the prior session's close,
            when the vendor had no last); None exactly when `underlying_price` is None.
        quotes: the contracts, in the vendor's order.
    """

    underlying: str = Field(min_length=1)
    expiry: dt.date
    underlying_price: Price | None = None
    underlying_price_source: Literal["last", "prev_close"] | None = None
    quotes: tuple[OptionQuote, ...]

    @model_validator(mode="after")
    def _one_series(self) -> Self:
        for q in self.quotes:
            if q.underlying != self.underlying or q.expiry != self.expiry:
                raise ValueError(
                    f"{q.symbol} belongs to {q.underlying} {q.expiry}, not {self.underlying} {self.expiry}"
                )
        if (self.underlying_price is None) != (self.underlying_price_source is None):
            raise ValueError("underlying_price_source is set exactly when underlying_price is")
        return self


class Expiration(Row):
    """One listed expiration date for an underlying.

    Attributes:
        underlying: the underlying's symbol.
        expiry: the expiration date.
    """

    underlying: str = Field(min_length=1)
    expiry: dt.date


class Instrument(Row):
    """A definition: what a symbol IS, kept apart from what it trades at.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        asset_class: what kind of instrument it is.
        description: the vendor's name for it.
        exchange: the vendor's listing-exchange code.
        underlying: for a derivative, the underlying's symbol.
        expiry: for a derivative, its expiration date.
        strike: for an option, its strike.
        right: for an option, call or put.
        multiplier: the deliverable multiplier (100 for a standard equity option).

    Reference data, all optional (a vendor that does not classify leaves them None):
        currency: the currency the instrument is quoted in.
        country: the issuer's country (an equity) or the fund's domicile.
        state: the issuer's state or region. Likewise `city`.
        sector: the issuer's sector. Likewise `industry_group` and `industry`, finer each.
        category_group: a fund's or index's broad category. Likewise `category`, finer.
        family: a fund's family (its sponsor's product line).
        market: the vendor's market grouping (`us_market`, ...).
        market_cap_class: the vendor's size class (`Large Cap`, ...): a label, never a number.
        isin: the ISIN, as the vendor wrote it.
        website: the issuer's or sponsor's website.
        summary: the vendor's prose description.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    asset_class: AssetClass
    description: str | None = None
    exchange: str | None = None
    underlying: str | None = None
    expiry: dt.date | None = None
    strike: Price | None = Field(default=None, gt=0)
    right: OptionRight | None = None
    multiplier: Count | None = None
    currency: str | None = None
    country: str | None = None
    state: str | None = None
    city: str | None = None
    sector: str | None = None
    industry_group: str | None = None
    industry: str | None = None
    category_group: str | None = None
    category: str | None = None
    family: str | None = None
    market: str | None = None
    market_cap_class: str | None = None
    isin: str | None = None
    website: str | None = None
    summary: str | None = None

    @model_validator(mode="after")
    def _option_terms(self) -> Self:
        terms = (self.underlying, self.expiry, self.strike, self.right)
        if self.asset_class is AssetClass.OPTION and any(t is None for t in terms):
            raise ValueError("an option instrument needs underlying, expiry, strike and right")
        if self.asset_class is not AssetClass.OPTION and (self.strike is not None or self.right is not None):
            raise ValueError(f"a {self.asset_class.value} instrument has no strike or right")
        return self


class CorporateActionKind(StrEnum):
    """What a corporate action did to the per-share price basis."""

    DIVIDEND = "dividend"
    SPLIT = "split"
    CAPITAL_GAIN = "capital_gain"


class CorporateAction(Row):
    """A dividend, split or capital-gain distribution: an event that moves the adjusted price basis.

    A consumer that stores adjusted bars incrementally reads these to learn that bars it already
    holds are on an older basis. Exactly one of `ratio` (a split) and `amount` (a cash event) is set.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        kind: dividend, split or capital gain.
        ex_date: the session the action took effect (the ex-date).
        ratio: for a split, new shares per old share (4 for a 4-for-1, 0.5 for a 1-for-2 reverse).
        amount: for a dividend or capital gain, cash per share.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    kind: CorporateActionKind
    ex_date: dt.date
    ratio: Decimal | None = Field(default=None, gt=0)
    amount: Price | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_measure(self) -> Self:
        split = self.kind is CorporateActionKind.SPLIT
        if split and (self.ratio is None or self.amount is not None):
            raise ValueError("a split carries a ratio and no amount")
        if not split and (self.amount is None or self.ratio is not None):
            raise ValueError(f"a {self.kind.value} carries an amount and no ratio")
        return self


class InstrumentState(StrEnum):
    """Why a vendor returned no data for a symbol.

    Members:
        NO_DATA: the vendor knows the symbol but had nothing in the requested window (a holiday,
            a weekend, a halt, or a symbol that stopped trading). Weak evidence on its own.
        NOT_FOUND: the vendor has no definition for the symbol at all (delisted and purged, or
            never listed). Strong evidence.
    """

    NO_DATA = "no_data"
    NOT_FOUND = "not_found"


class InstrumentStatus(Row):
    """A typed answer for a symbol that produced no rows: the vendor's reason, not an exception.

    A fallback chain treats an answer made only of `InstrumentStatus` rows as empty and falls through.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        state: no data in the window, or no such symbol.
        detail: one line of the vendor's own evidence, when it gave any.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    state: InstrumentState
    detail: str | None = None


class Observation(Row):
    """One point of a named reference series (an economic or index series), as one vintage saw it.

    Attributes:
        series_id: the vendor's series identifier.
        obs_date: the observation date (the period the value describes).
        value: the value, exact as published; None when the vendor marked it missing.
        units: the transform the value is in (vendor vocabulary, e.g. `lin` for levels, `pch` for
            percent change); the same series in two units is two different numbers.
        vintage_date: the first day this value was the published one (ALFRED's `realtime_start`);
            None when the endpoint carries no vintage information (latest values only).
    """

    series_id: str = Field(min_length=1)
    obs_date: dt.date
    value: Decimal | None = None
    units: str = Field(min_length=1)
    vintage_date: dt.date | None = None


class SeriesVintage(Row):
    """One date on which a series' published values changed (a release or a revision).

    Attributes:
        series_id: the vendor's series identifier.
        vintage_date: the date of the vintage.
    """

    series_id: str = Field(min_length=1)
    vintage_date: dt.date


class ReleaseDate(Row):
    """One date on which a release is published (past) or scheduled to be (future).

    Attributes:
        release_id: the vendor's release identifier.
        release_date: the publication date, in the vendor's own calendar (no time of day: a vendor
            that publishes the time states it elsewhere).
    """

    release_id: str = Field(min_length=1)
    release_date: dt.date


class FundHolding(Row):
    """One line of a fund's published holdings file.

    Every line with a weight is a row, cash and futures lines included; `symbol` is None for a
    line the vendor gave no ticker.

    Attributes:
        fund: the fund's ticker.
        as_of: the date the holdings are as of.
        name: the vendor's name for the holding.
        symbol: the holding's ticker, None when the vendor gave none.
        identifier: the vendor's security identifier (CUSIP-style), None when absent.
        sedol: the SEDOL, None when absent.
        weight_pct: weight in the fund, in percent as published (0-100 scale).
        shares: shares (or contracts, or currency units) held, None when absent.
        sector: the vendor's sector label, None when absent.
        currency: the holding's local currency, None when absent.
    """

    fund: str = Field(min_length=1)
    as_of: dt.date
    name: str | None = None
    symbol: str | None = None
    identifier: str | None = None
    sedol: str | None = None
    weight_pct: Decimal
    shares: Decimal | None = None
    sector: str | None = None
    currency: str | None = None


class CalendarEvent(Row):
    """One scheduled economic release or event.

    Numbers keep the vendor's string beside the parsed value: `"254K"` is `254000`, `"0.3%"` is
    `0.3`, a blank is None, and a string that is not a number parses to None with the raw kept.

    Attributes:
        title: the vendor's title for the event.
        country: the vendor's region code (a currency code for most calendars).
        ts_event: when the event is scheduled (UTC).
        impact: the vendor's expected-impact label.
        forecast: the consensus as the vendor wrote it. Likewise `previous`, `actual`.
        forecast_value: `forecast` parsed. Likewise `previous_value`, `actual_value`.
    """

    title: str = Field(min_length=1)
    country: str = Field(min_length=1)
    ts_event: UtcDatetime
    impact: str | None = None
    forecast: str | None = None
    previous: str | None = None
    actual: str | None = None
    forecast_value: Decimal | None = None
    previous_value: Decimal | None = None
    actual_value: Decimal | None = None


class Fundamentals(Row):
    """One instrument's fundamentals snapshot, as the vendor published it when asked.

    Every ratio is a FRACTION (`0.0118` is 1.18%), whatever unit the vendor sends; each adapter
    converts at its edge. A field the vendor did not publish (an ETF has no earnings) is None.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        instrument_type: the vendor's instrument type (`EQUITY`, `ETF`, `INDEX`, ...).
        currency: the currency prices and the market cap are in.
        price: the latest regular-session price the snapshot was taken against.
        market_cap: market capitalisation, in `currency`.
        shares_outstanding: shares outstanding.
        average_volume: average daily volume (the vendor's window).
        high_52w: the 52-week high. Likewise `low_52w`.
        pe_trailing: price over trailing twelve-month earnings. Likewise `pe_forward` (estimates).
        beta: the vendor's beta against its benchmark.
        dividend_yield: the indicated annual dividend over price (fraction).
        trailing_dividend_yield: the trailing twelve-month dividends over price (fraction).
        short_pct_float: shares sold short over the float (fraction).
        profit_margin: net income over revenue (fraction).
        revenue_growth: year-over-year quarterly revenue growth (fraction).
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    instrument_type: str | None = None
    currency: str | None = None
    price: Price | None = None
    market_cap: Decimal | None = Field(default=None, ge=0)
    shares_outstanding: Count | None = None
    average_volume: Count | None = None
    high_52w: Price | None = None
    low_52w: Price | None = None
    pe_trailing: Decimal | None = None
    pe_forward: Decimal | None = None
    beta: Decimal | None = None
    dividend_yield: Decimal | None = Field(default=None, ge=0)
    trailing_dividend_yield: Decimal | None = Field(default=None, ge=0)
    short_pct_float: Decimal | None = Field(default=None, ge=0)
    profit_margin: Decimal | None = None
    revenue_growth: Decimal | None = None


class EarningsEvent(Row):
    """One earnings release: scheduled (no `eps_reported` yet) or reported.

    Attributes:
        symbol: the normalised symbol.
        vendor_symbol: the vendor's identifier for it.
        ts_event: when the release is (or was) scheduled (UTC).
        event_date: its date in the exchange's own zone (what `EarningsQuery` ranges over).
        eps_estimate: the consensus earnings per share before the release.
        eps_reported: the reported earnings per share, None until reported.
        surprise_pct: the reported surprise against the estimate, in PERCENT as the vendor wrote it.
    """

    symbol: str = Field(min_length=1)
    vendor_symbol: str = Field(min_length=1)
    ts_event: UtcDatetime
    event_date: dt.date
    eps_estimate: Decimal | None = None
    eps_reported: Decimal | None = None
    surprise_pct: Decimal | None = None


class RateBucket(BaseModel):
    """One range of a rate distribution and the probability the rate falls in it.

    Attributes:
        low_bps: the range's lower edge, in basis points.
        high_bps: its upper edge, in basis points (equal to `low_bps` for a point).
        prob_pct: the probability, in PERCENT (0-100) as the vendor wrote it.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    low_bps: int
    high_bps: int
    prob_pct: Decimal = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.high_bps < self.low_bps:
            raise ValueError(f"range {self.low_bps}-{self.high_bps} bps is reversed")
        return self


class RateDistribution(Row):
    """A market-implied distribution of a short-term rate over one future reference window.

    One row per observation date and window. Rates are in basis points and probabilities in
    PERCENT, as the vendor publishes them; a statistic the vendor did not publish is None.

    Attributes:
        observed: the date the distribution was estimated (the observation date).
        window_start: the first day of the reference window the distribution describes. It is a
            window, not a policy meeting: a consumer that wants meetings maps windows to them.
        target_low_bps: the lower edge of the policy target range in force on `observed`, None
            when not published. Likewise `target_high_bps` (both or neither).
        rate_p25_bps: the distribution's 25th percentile. Likewise `rate_mean_bps`,
            `rate_mode_bps`, `rate_p75_bps`.
        prob_below_pct: the probability the rate falls below the target range in force on
            `observed`. Likewise `prob_above_pct`, above it.
        buckets: the probability of each published range, ordered by `low_bps`, one per range.
    """

    observed: dt.date
    window_start: dt.date
    target_low_bps: int | None = None
    target_high_bps: int | None = None
    rate_p25_bps: Decimal | None = None
    rate_mean_bps: Decimal | None = None
    rate_mode_bps: Decimal | None = None
    rate_p75_bps: Decimal | None = None
    prob_below_pct: Decimal | None = Field(default=None, ge=0)
    prob_above_pct: Decimal | None = Field(default=None, ge=0)
    buckets: tuple[RateBucket, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.target_low_bps is None) != (self.target_high_bps is None):
            raise ValueError("target_low_bps and target_high_bps are both set or both None")
        lows = [b.low_bps for b in self.buckets]
        if lows != sorted(set(lows)):
            raise ValueError("buckets are ordered by low_bps, one per range")
        return self

    @property
    def prob_within_pct(self) -> Decimal | None:
        """The probability the rate stays inside the target range: 100 minus below and above.

        None when either side is unpublished, never a guess.
        """
        if self.prob_below_pct is None or self.prob_above_pct is None:
            return None
        return Decimal(100) - self.prob_below_pct - self.prob_above_pct

    @property
    def modal(self) -> RateBucket | None:
        """The most probable bucket (a tie goes to the lower range); None with no buckets."""
        best: RateBucket | None = None
        for b in self.buckets:
            if best is None or b.prob_pct > best.prob_pct:
                best = b
        return best
