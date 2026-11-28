"""Tradier payload models -> market-ports rows. Pure functions, no I/O.

The option mapping keeps the behaviour of the reference chain ingester this adapter was
characterised against (`tests/market_ports_tests/adapters/tradier/test_characterization.py`), with four deliberate
differences, each tested:

1. An absent count (volume, open interest, sizes) is `None`, never `0`.
2. A contract with no strike, or an `option_type` other than `call`/`put`, is a contract
   violation, not a skipped row or a silent put.
3. A non-numeric string where a number belongs is a contract violation, not a `None`.
4. Values derived from the application's own inputs (spread, vanna, charm, days to expiry, a
   self-computed greek fallback) are not produced here; they belong to the consumer.
"""

from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal
from typing import TypedDict

from market_ports.adapters.tradier._payloads import Greeks, OptionPayload, QuotePayload
from market_ports.fetcher import Receipt
from market_ports.models import OptionQuote, OptionRight, Quote

__all__ = ["GREEK_MAX", "IV_MAX", "Finite", "epoch_ms", "greeks_ts", "option_quote", "quote", "within"]

#: Implied volatility at or above this (500%) is vendor garbage, kept as None.
IV_MAX = 5.0
#: Gamma and vega above this are vendor garbage, kept as None.
GREEK_MAX = 1e6


def epoch_ms(v: int | None) -> dt.datetime | None:
    """Tradier `trade_date` (epoch milliseconds) -> aware UTC. Zero or absent = no trade time.

    An index quote carries `trade_date: 0`: there is no last trade, and 1970 is not one.
    """
    return dt.datetime.fromtimestamp(v / 1000, dt.UTC) if v and v > 0 else None


def within(x: float | None, lo: float, hi: float) -> float | None:
    """`x` if it lies in [lo, hi], else None: an impossible greek is unknown, not data."""
    return x if x is not None and lo <= x <= hi else None


def _iv(x: float | None) -> float | None:
    return x if x is not None and 0.0 < x < IV_MAX else None


def _kept(name: str, raw: float | None, kept: float | None, receipt: Receipt) -> float | None:
    """`kept`, counting a vendor value nulled for range as `out_of_range:<name>` (never silent)."""
    if raw is not None and kept is None:
        receipt.drop(f"out_of_range:{name}")
    return kept


class Finite:
    """Null a vendor number that is NaN or infinite, counted on the receipt (never silent).

    `Finite(receipt)("open", value)` is `value`, or None with `out_of_range:open` counted. Tradier
    answers `NaN` for a price it does not hold; that one field is unknown, and the row's other
    fields (and the body's other rows) are still data.
    """

    __slots__ = ("_receipt",)

    def __init__(self, receipt: Receipt) -> None:
        self._receipt = receipt

    def __call__[N: (Decimal, float)](self, name: str, value: N | None) -> N | None:
        if value is None or (value.is_finite() if isinstance(value, Decimal) else math.isfinite(value)):
            return value
        self._receipt.drop(f"out_of_range:{name}")
        return None


def greeks_ts(raw: str | None) -> dt.datetime | None:
    """`greeks.updated_at` -> aware UTC. ISO 8601 or `YYYY-MM-DD HH:MM:SS`; naive is UTC.

    Tradier's naive greek timestamps are UTC (an ET reading places them in the future).
    Unparseable is None: a bad timestamp never blocks the contract's quote.
    """
    if not raw:
        return None
    try:
        d = dt.datetime.fromisoformat(raw.strip().replace(" ", "T").replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=dt.UTC)).astimezone(dt.UTC)


class _Session(TypedDict):
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    prev_close: Decimal | None
    change: Decimal | None
    change_pct: Decimal | None


def _session(p: QuotePayload | OptionPayload, px: Finite) -> _Session:
    """The session prices a quote and a chain contract both carry, each made finite or None."""
    return {
        "open": px("open", p.open),
        "high": px("high", p.high),
        "low": px("low", p.low),
        "close": px("close", p.close),
        "prev_close": px("prev_close", p.prevclose),
        "change": px("change", p.change),
        "change_pct": px("change_pct", p.change_percentage),
    }


def quote(p: QuotePayload, receipt: Receipt) -> Quote:
    """One `quotes.quote` element as a `Quote`. A non-finite price is None, counted (`Finite`)."""
    px = Finite(receipt)
    return Quote(
        symbol=p.symbol.upper(),
        vendor_symbol=p.symbol,
        bid=px("bid", p.bid),
        ask=px("ask", p.ask),
        bid_size=p.bidsize,
        ask_size=p.asksize,
        last=px("last", p.last),
        last_size=p.last_volume,
        **_session(p, px),
        volume=p.volume,
        ts_event=epoch_ms(p.trade_date),
        source=receipt.source,
        ts_recv=receipt.received_at,
    )


def _mid(bid: Decimal | None, ask: Decimal | None, last: Decimal | None) -> Decimal | None:
    # A real zero bid is a quote: only an absent side falls back to `last`.
    return (bid + ask) / 2 if bid is not None and ask is not None else last


def option_quote(p: OptionPayload, underlying: str, expiry: dt.date, receipt: Receipt) -> OptionQuote:
    """One `options.option` element as an `OptionQuote` of `underlying` / `expiry`.

    `iv` is the live mid volatility only (`mid_iv`); the vendor's smoothed volatility is kept
    apart in `smoothed_iv`, never substituted. Out-of-range iv, delta, gamma and vega are None,
    and so is any non-finite price or greek, each counted on the receipt as
    `out_of_range:<field>`.
    """
    g = p.greeks or Greeks()
    px = Finite(receipt)
    bid, ask, last = px("bid", p.bid), px("ask", p.ask), px("last", p.last)
    return OptionQuote(
        symbol=p.symbol.upper(),
        vendor_symbol=p.symbol,
        underlying=underlying,
        expiry=expiry,
        strike=p.strike,
        right=OptionRight.CALL if p.option_type == "call" else OptionRight.PUT,
        bid=bid,
        ask=ask,
        last=last,
        mid=_mid(bid, ask, last),
        bid_size=p.bidsize,
        ask_size=p.asksize,
        last_size=p.last_volume,
        volume=p.volume,
        average_volume=p.average_volume,
        open_interest=p.open_interest,
        **_session(p, px),
        iv=_kept("iv", g.mid_iv, _iv(g.mid_iv), receipt),
        bid_iv=px("bid_iv", g.bid_iv),
        ask_iv=px("ask_iv", g.ask_iv),
        smoothed_iv=px("smoothed_iv", g.smv_vol),
        delta=_kept("delta", g.delta, within(g.delta, -1.0, 1.0), receipt),
        gamma=_kept("gamma", g.gamma, within(g.gamma, 0.0, GREEK_MAX), receipt),
        theta=px("theta", g.theta),
        vega=_kept("vega", g.vega, within(g.vega, 0.0, GREEK_MAX), receipt),
        rho=g.rho,
        phi=g.phi,
        greeks_ts=greeks_ts(g.updated_at),
        expiration_type=p.expiration_type,
        contract_size=p.contract_size,
        ts_event=epoch_ms(p.trade_date),
        source=receipt.source,
        ts_recv=receipt.received_at,
    )
