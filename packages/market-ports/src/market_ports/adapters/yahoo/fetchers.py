"""The yfinance fetchers: `Ticker.history` per symbol (and per `1m` span), watched on the wire.

yfinance is synchronous and makes its own HTTP requests (curl_cffi), so `extract` runs each call
on a worker thread through the adapter's `MeteredSession` (`session.py`), which takes a budget
permit before EVERY request yfinance sends and records what came back. No yfinance code is
patched and no yfinance setting is changed. `Ticker(session=)` does swap yfinance's process-wide
session, so each call runs inside `SessionSwap.around`, which puts the process's own session,
cookie and crumb back when the call ends.

How one call ends:

- `YFRateLimitError` (always raised by yfinance) -> `RateLimited`.
- A rate-budget refusal inside the call -> `BudgetExhausted`, re-raised after it (yfinance would
  otherwise swallow it).
- A chart request that failed on the transport, a chart answer other than 2xx/404, or NO chart
  answer at all -> `Unverified` / `VendorError`: an empty frame is not evidence of anything.
- Yahoo answered and the frame is empty -> an `InstrumentStatus` (`no_data` / `not_found`).
- Any other `YFException` (raised instead of the empty frame when the consumer set the global
  `yf.config.debug.hide_exceptions = False`) is judged exactly like an empty frame: by what the
  wire saw. That global switch therefore changes nothing here, in either direction.
- Any other exception propagates: a TypeError after a yfinance upgrade is a bug to see, not a
  tier to fall through.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, override

from pydantic import BaseModel

from market_ports.adapters._util import require_extra
from market_ports.adapters.yahoo.aliases import to_yahoo
from market_ports.adapters.yahoo.payload import action_rows, bar_rows, frame_payload
from market_ports.adapters.yahoo.query import INTERVALS, INTRADAY_REACH, spans
from market_ports.adapters.yahoo.session import (
    YF_LOCK,
    Answer,
    CallObserver,
    SessionSwap,
    import_vendor,
    loop_lock,
    metered_session,
    observing,
    permit_from,
)
from market_ports.errors import RateLimited, Unverified, VendorError
from market_ports.fetcher import Fetcher, Receipt
from market_ports.hooks import AttemptFailedEvent
from market_ports.http import FetchContext
from market_ports.models import Adjustment, Row
from market_ports.queries import DAILY, ActionsQuery, BarsQuery

__all__ = ["Options", "TickerFactory", "YahooActions", "YahooBars"]

#: Builds a yfinance `Ticker` (or a stand-in with `history` and `get_history_metadata`) for a
#: Yahoo symbol, over the adapter's session.
type TickerFactory = Callable[[str, Any], Any]


@dataclass(frozen=True, slots=True)
class Options:
    """The price-basis knobs, fixed when the provider is built (`yfinance_provider`).

    Attributes:
        auto_adjust: OHLC dividend- and split-adjusted (`SPLIT_DIV`); False keeps them
            split-adjusted only (`SPLIT`) with Yahoo's adjusted close in `adj_close`.
        repair: let yfinance reconstruct bars it judges bad (extra requests; needs scipy).
        rounding: round to the instrument's `priceHint` decimals; False keeps Yahoo's float32s.
        prepost: include pre- and post-market intraday bars.
        timeout_s: per-request timeout yfinance applies.
        proxy: send every request through this proxy URL.
    """

    auto_adjust: bool = False
    repair: bool = False
    rounding: bool = False
    prepost: bool = False
    timeout_s: float = 20.0
    proxy: str | None = None

    @property
    def basis(self) -> Adjustment:
        """`SPLIT_DIV` with `auto_adjust`, else `SPLIT`."""
        return Adjustment.SPLIT_DIV if self.auto_adjust else Adjustment.SPLIT


def _yf_errors() -> Any:
    return require_extra("yfinance.exceptions", "yfinance")


def _default_factory(vendor_symbol: str, session: Any) -> Any:
    yf = require_extra("yfinance", "yfinance")
    return yf.Ticker(vendor_symbol, session=session)


class _Yahoo[Q: (BarsQuery, ActionsQuery)](Fetcher[Q, Row], abstract=True):
    def __init__(self, options: Options, ticker: TickerFactory | None, session: Any) -> None:
        self.options = options
        self._ticker: TickerFactory = ticker or _default_factory
        self._session = session  # None: built lazily (curl_cffi is imported at first fetch)
        self._swap = SessionSwap()

    def _windows(self, query: Q, now: dt.datetime) -> tuple[str, list[tuple[Any, Any]]]:
        raise NotImplementedError  # pragma: no cover - both subclasses define it

    def _history(self, t: Any, lo: Any, hi: Any, interval: str, actions: bool) -> Any:
        o = self.options
        return t.history(
            start=lo,
            end=hi,
            interval=interval,
            auto_adjust=o.auto_adjust,
            repair=o.repair,
            actions=actions,
            prepost=o.prepost,
            back_adjust=False,
            keepna=False,
            rounding=o.rounding,
            timeout=o.timeout_s,
        )

    def _call(
        self, obs: CallObserver, symbol: str, interval: str, windows: list[tuple[Any, Any]], actions: bool
    ) -> tuple[dict[str, Any], list[_Problem]]:
        """Every window of one symbol (worker thread); returns the payload and the empty windows' problems."""
        yf_exc = _yf_errors()
        vendor = to_yahoo(symbol)
        t = self._ticker(vendor, self._session)
        frames: list[Any] = []
        empty: list[tuple[list[Answer], list[str]]] = []
        for lo, hi in windows:
            mark = obs.mark()
            try:
                frame = self._history(t, lo, hi, interval, actions)
            except yf_exc.YFRateLimitError:
                raise
            except yf_exc.YFException:
                # `hide_exceptions = False` raises the empty answer (YFPricesMissingError,
                # YFTzMissingError); yfinance's own look-ups raise their kin. Either way the wire
                # observation below decides what the empty window means.
                frame = None
            except Exception:
                answers, failures = obs.since(mark)
                if not failures and not any(a.bad for a in answers):
                    raise  # not tied to a failed request: a bug to see, not a tier to fall through
                frame = None  # yfinance re-raised (or tripped over) the transport failure it saw
            frames.append(frame)
            if frame is None or not len(frame.index):
                empty.append(obs.since(mark))
        payload = frame_payload(symbol, vendor, frames, self._metadata(obs, t))
        known = bool(payload["meta"].get("instrumentType"))
        problems = [p for answers, failures in empty if (p := _problem(vendor, answers, failures, known)) is not None]
        return payload, problems

    @staticmethod
    def _metadata(obs: CallObserver, t: Any) -> Mapping[str, Any]:
        """The symbol's history metadata; `{}` when its look-up tripped over a failed request.

        yfinance resolves the symbol's timezone first (its cache, else a probe, else `Ticker.info`);
        with no answer at all, 1.8 raises a TypeError from inside that look-up (`k in self.info`
        on a None). Tied to a request that failed, that is the wire's verdict (blind), not a bug:
        the evidence rule then reads the symbol as unverified. Untied, it propagates.
        """
        try:
            return t.get_history_metadata()  # type: ignore[no-any-return]
        except _yf_errors().YFRateLimitError:
            raise
        except Exception:
            if not obs.failures and not any(a.bad for a in obs.answers):
                raise
            return {}

    async def _one(
        self, ctx: FetchContext, symbol: str, interval: str, windows: list[tuple[Any, Any]], actions: bool
    ) -> dict[str, Any]:
        yf_exc = _yf_errors()
        obs = CallObserver(permit=permit_from(asyncio.get_running_loop(), ctx.acquire_permit))

        def run() -> tuple[dict[str, Any], list[_Problem]]:
            with YF_LOCK, self._swap.around(), observing(obs):
                return self._call(obs, symbol, interval, windows, actions)

        try:
            async with loop_lock():  # wait for the turn here, not on a pinned worker thread
                payload, problems = await asyncio.to_thread(run)
        except yf_exc.YFRateLimitError as exc:
            if obs.refused is not None:
                raise obs.refused from None
            ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, 429, type(exc).__name__))
            raise RateLimited(ctx.provider, f"Yahoo rate-limited {to_yahoo(symbol)}", 429) from exc
        if obs.refused is not None:
            raise obs.refused
        for a in obs.answers:
            if a.bad:
                ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, a.status, "ChartRefused"))
        for name in obs.failures:
            ctx.hooks.attempt_failed(AttemptFailedEvent(ctx.provider, obs.requests, None, name))
        if problems:
            status, detail = problems[0]
            if status is not None:
                raise VendorError(ctx.provider, detail, status)
            raise Unverified(ctx.provider, detail)
        return payload

    def _ensure_session(self) -> None:
        if self._session is None:
            self._session = metered_session(proxy=self.options.proxy)

    async def _extract(self, query: Q, ctx: FetchContext, actions: bool) -> Any:
        try:
            interval, windows = self._windows(query, ctx.clock())
        except ValueError as exc:
            raise VendorError(ctx.provider, str(exc)) from None
        await import_vendor()  # a cold first import must not stall the loop (`session.import_vendor`)
        self._ensure_session()
        return {"symbols": [await self._one(ctx, s, interval, windows, actions) for s in query.symbols]}


#: An empty window that is not evidence of anything: (HTTP status or None, why).
type _Problem = tuple[int | None, str]


def _problem(vendor: str, answers: list[Answer], failures: list[str], known: bool) -> _Problem | None:
    """Why an empty window is not a genuine empty, or None when Yahoo was seen saying so.

    `known` (the metadata names an instrument type) stands in for a request only when the window
    made none at all: yfinance served it from its own cache of an earlier answer.
    """
    if any(a.evidence for a in answers):
        return None
    if known and not answers and not failures:
        return None
    if bad := [a for a in answers if a.bad]:
        what = "a body that is not chart JSON" if not bad[-1].chart else f"HTTP {bad[-1].status}"
        return bad[-1].status, f"{vendor}: Yahoo's chart answered {what}; empty is not evidence"
    if failures:
        return None, f"{vendor}: the chart request failed ({failures[-1]}); empty is not evidence"
    return None, f"{vendor}: Yahoo's chart was never answered for the window; empty is not evidence"


class YahooBars(_Yahoo[BarsQuery]):
    """Session or intraday bars (`BARS_DAILY` / `BARS_INTRADAY`), basis fixed by `Options`.

    Args:
        options: the basis knobs.
        ticker: replaces `yfinance.Ticker` (tests).
        session: the session yfinance sends through (default: a `MeteredSession` built at first use).
        daily: serve session bars only (True) or intraday bars only (False).
    """

    query_model: ClassVar[type[BaseModel]] = BarsQuery
    #: Intraday intervals reach back `INTRADAY_REACH`; session bars are not limited.
    reach: ClassVar[Mapping[int, dt.timedelta] | dt.timedelta | None] = INTRADAY_REACH

    def __init__(
        self, options: Options, *, daily: bool, ticker: TickerFactory | None = None, session: Any = None
    ) -> None:
        super().__init__(options, ticker, session)
        self.basis: Adjustment | None = options.basis
        self._daily = daily

    @override
    def _windows(self, query: BarsQuery, now: dt.datetime) -> tuple[str, list[tuple[Any, Any]]]:
        interval = INTERVALS.get(query.interval_s)
        if interval is None or (query.interval_s == DAILY) != self._daily:
            served = "1d" if self._daily else "1m, 2m, 5m, 15m, 30m, 1h or 90m"
            raise ValueError(f"interval_s={query.interval_s} is not served here ({served})")
        if self._daily:
            return interval, [(query.start_date, query.end_date)]  # yfinance's `end` is exclusive
        return interval, list(spans(query, now))

    @override
    async def extract(self, query: BarsQuery, ctx: FetchContext) -> Any:
        return await self._extract(query, ctx, actions=False)

    @override
    def transform(self, query: BarsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        return bar_rows(data, receipt, query=query, basis=self.options.basis)


class YahooActions(_Yahoo[ActionsQuery]):
    """Dividends, splits and capital gains (`CORPORATE_ACTIONS`). Arguments as `YahooBars`."""

    query_model: ClassVar[type[BaseModel]] = ActionsQuery

    def __init__(self, options: Options, *, ticker: TickerFactory | None = None, session: Any = None) -> None:
        super().__init__(options, ticker, session)

    @override
    def _windows(self, query: ActionsQuery, now: dt.datetime) -> tuple[str, list[tuple[Any, Any]]]:
        return "1d", [(query.start, query.end)]

    @override
    async def extract(self, query: ActionsQuery, ctx: FetchContext) -> Any:
        return await self._extract(query, ctx, actions=True)

    @override
    def transform(self, query: ActionsQuery, data: Any, receipt: Receipt) -> Sequence[Row]:
        return action_rows(data, receipt, query=query)
