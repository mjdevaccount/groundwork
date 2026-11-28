"""The Tradier REST fetchers end to end through a bound provider, over recorded HTTP."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from market_ports import (
    Adjustment,
    Bar,
    Capability,
    ChainSnapshot,
    ContractViolation,
    DeadSymbol,
    Expiration,
    FallbackChain,
    Hooks,
    InstrumentStatus,
    Quote,
    RateLimited,
    VendorError,
)
from market_ports.adapters.tradier import (
    RATES,
    RETRY,
    SANDBOX_URL,
    TRADIER,
    WINDOW_S,
    quota_category,
    quota_violation,
    tradier_provider,
)
from market_ports.adapters.tradier.plugin import (
    EXPIRY_AHEAD_S,
    EXPIRY_PAST_S,
    MIN_REFUSAL_WAIT_S,
    believable_reset,
    register_providers,
)
from market_ports.hooks import AttemptFailedEvent, ContractViolationEvent, DroppedEvent, QuotaEvent
from market_ports.http import NO_RETRY
from market_ports.queries import BarsQuery
from market_ports.registry import load_registry
from market_ports.testing import replay_client
from market_ports_tests.conftest import T0

TOKEN = "test-token-not-real"
#: 1,000,000 s after the epoch: the quota-arithmetic tests' "now".
EPOCH_1M = dt.datetime.fromtimestamp(1_000_000, dt.UTC)
QUOTE = {"quotes": {"quote": {"symbol": "ABC", "last": 10.5, "close": 10.0, "trade_date": 1893596400000}}}
CHAIN = {
    "options": {
        "option": [
            {"symbol": "ABC300118C00010000", "strike": 10, "option_type": "call", "bid": 0.5, "ask": 0.6},
            {"symbol": "ABC300118P00010000", "strike": 10, "option_type": "put", "bid": 0.4, "ask": 0.45},
        ]
    }
}
LIMITS = {
    "X-Ratelimit-Allowed": "120",
    "X-Ratelimit-Used": "7",
    "X-Ratelimit-Available": "113",
    "X-Ratelimit-Expiry": "1893596460000",
}
WIRE = Path(__file__).parent / "wire"
DAYS = BarsQuery.daily(["ABC"], dt.date(2030, 1, 1), dt.date(2030, 1, 3))


def _bind(
    routes: dict[tuple[str, str], object], provider: Any = TRADIER, retry: Any = None, **hooks: object
) -> tuple[Any, list[httpx.Request]]:
    client, rec = replay_client(routes)
    bound = provider.bind(
        credentials={"token": TOKEN}, client=client, hooks=Hooks(**hooks), clock=lambda: T0, retry=retry
    )  # type: ignore[arg-type]
    return bound, rec.requests


def _quota_refusal(seconds: float) -> httpx.Response:
    """The recorded over-limit answer, its window moved to `seconds` from now."""
    rec = json.loads((WIRE / "quota_violation.json").read_text())
    expiry = str(int((T0.timestamp() + seconds) * 1000))
    headers = {**rec["headers"], "X-Ratelimit-Expiry": expiry}
    return httpx.Response(rec["status"], headers=headers, text=rec["body"].replace("1893596460000", expiry))


async def test_quotes_request_shape_and_rows() -> None:
    bound, requests = _bind({("GET", "/v1/markets/quotes"): QUOTE})
    rows = await bound.fetch(Capability.QUOTES, {"symbols": ["abc", " def "]})
    req = requests[0]
    assert str(req.url).startswith("https://api.tradier.com/v1/markets/quotes?")
    assert dict(req.url.params) == {"symbols": "ABC,DEF", "greeks": "false"}
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert req.headers["Accept"] == "application/json"
    assert rows == [
        Quote(
            symbol="ABC",
            vendor_symbol="ABC",
            last=Decimal("10.5"),
            close=Decimal("10.0"),
            ts_event=dt.datetime(2030, 1, 2, 15, 0, tzinfo=dt.UTC),
            source="tradier",
            ts_recv=T0,
        )
    ]


async def test_chain_quotes_the_spot_then_reads_the_chain() -> None:
    bound, requests = _bind({("GET", "/v1/markets/quotes"): QUOTE, ("GET", "/v1/markets/options/chains"): CHAIN})
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "abc", "expiration": "2030-01-18"})
    assert [(r.url.path, dict(r.url.params)) for r in requests] == [
        ("/v1/markets/quotes", {"symbols": "ABC", "greeks": "false"}),
        ("/v1/markets/options/chains", {"symbol": "ABC", "expiration": "2030-01-18", "greeks": "true"}),
    ]
    assert isinstance(snap, ChainSnapshot)
    assert (snap.underlying_price, snap.underlying_price_source) == (Decimal("10.5"), "last")
    assert [q.mid for q in snap.quotes] == [Decimal("0.55"), Decimal("0.425")]


async def test_no_expiration_asks_for_the_nearest_listed_one() -> None:
    listed = {"expirations": {"date": ["2030-01-25", "2030-01-18"]}}
    bound, requests = _bind(
        {("GET", "/v1/markets/options/expirations"): listed, ("GET", "/v1/markets/options/chains"): CHAIN},
        provider=tradier_provider(underlying_price=False),
    )
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC"})
    assert snap.expiry == dt.date(2030, 1, 18) and snap.underlying_price is None
    assert requests[-1].url.params["expiration"] == "2030-01-18"


async def test_no_listed_expiration_is_no_snapshot_and_no_chain_request() -> None:
    bound, requests = _bind({("GET", "/v1/markets/options/expirations"): {"expirations": None}})
    assert await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC"}) == []
    assert [r.url.path for r in requests] == ["/v1/markets/options/expirations"]


async def test_the_spot_falls_back_to_the_close_and_says_so() -> None:
    no_last = {"quotes": {"quote": {"symbol": "ABC", "close": 10.0}}}
    bound, _ = _bind({("GET", "/v1/markets/quotes"): no_last, ("GET", "/v1/markets/options/chains"): CHAIN})
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": "2030-01-18"})
    assert (snap.underlying_price, snap.underlying_price_source) == (Decimal("10.0"), "prev_close")


async def test_without_the_spot_knob_no_quote_is_requested() -> None:
    bound, requests = _bind(
        {("GET", "/v1/markets/options/chains"): CHAIN}, provider=tradier_provider(underlying_price=False)
    )
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": "2030-01-18"})
    assert [r.url.path for r in requests] == ["/v1/markets/options/chains"]
    assert (snap.underlying_price, snap.underlying_price_source) == (None, None)


async def test_expiration_timesales_and_history_request_shapes() -> None:
    bound, requests = _bind(
        {
            ("GET", "/v1/markets/options/expirations"): {"expirations": {"date": ["2030-01-18"]}},
            ("GET", "/v1/markets/timesales"): {"series": {"data": {"timestamp": 1893598200, "close": 1}}},
            ("GET", "/v1/markets/history"): {"history": {"day": {"date": "2030-01-02", "close": 1}}},
        },
        provider=tradier_provider(session_filter="all", include_all_roots=False),
    )
    exp = await bound.fetch(Capability.OPTION_EXPIRATIONS, {"symbol": "ABC"})
    window = {"symbols": ["ABC"], "start": "2030-01-02T14:30:00Z", "end": "2030-01-02T21:00:00Z", "interval_s": 900}
    ts = await bound.fetch(Capability.BARS_INTRADAY, window)
    hist = await bound.fetch(Capability.BARS_DAILY, DAYS.model_dump())
    assert [dict(r.url.params) for r in requests] == [
        {"symbol": "ABC", "includeAllRoots": "false", "strikes": "false"},
        {
            "symbol": "ABC",
            "interval": "15min",
            "session_filter": "all",
            "start": "2030-01-02 09:30",  # New York wall time
            "end": "2030-01-02 15:59",  # [start, end): the last minute that can start a bar
        },
        {"symbol": "ABC", "interval": "daily", "start": "2030-01-01", "end": "2030-01-02"},
    ]
    assert isinstance(exp[0], Expiration)
    assert isinstance(ts[0], Bar) and (ts[0].interval_s, ts[0].adjustment) == (900, Adjustment.RAW)
    assert isinstance(hist[0], Bar) and (hist[0].trade_date, hist[0].adjustment) == (
        dt.date(2030, 1, 2),
        Adjustment.SPLIT,
    )


async def test_one_request_per_symbol_and_a_symbol_with_nothing_is_a_status() -> None:
    day = {"history": {"day": {"date": "2030-01-02", "close": 1}}}
    bound, requests = _bind({("GET", "/v1/markets/history"): [day, {"history": None}]})
    rows = await bound.fetch(Capability.BARS_DAILY, {**DAYS.model_dump(), "symbols": ["ABC", "XYZ"]})
    assert [r.url.params["symbol"] for r in requests] == ["ABC", "XYZ"]
    assert isinstance(rows[0], Bar) and rows[0].symbol == "ABC"
    assert isinstance(rows[1], InstrumentStatus) and (rows[1].symbol, rows[1].state) == ("XYZ", "no_data")


@pytest.mark.parametrize(
    ("capability", "interval_s", "match"),
    [
        (Capability.BARS_INTRADAY, 120, "1min|serves 60, 300, 900"),
        (Capability.BARS_INTRADAY, 86_400, "serves 60, 300, 900"),
        (Capability.BARS_DAILY, 60, "session bars"),
    ],
)
def test_a_bar_length_tradier_does_not_serve_is_refused(capability: Capability, interval_s: int, match: str) -> None:
    start = dt.datetime(2030, 1, 2, tzinfo=dt.UTC)
    params = {"symbols": ["ABC"], "start": start, "end": start + dt.timedelta(days=1), "interval_s": interval_s}
    with pytest.raises(ValidationError, match=match):
        TRADIER.fetcher(capability).transform_query(params)


async def test_today_s_session_bar_is_partial_until_the_close() -> None:
    day = {"history": {"day": [{"date": "2030-01-01", "close": 1}, {"date": "2030-01-02", "close": 1}]}}
    bound, _ = _bind({("GET", "/v1/markets/history"): day})  # T0 = 2030-01-02 15:00Z, 10:00 New York
    rows = await bound.fetch(
        Capability.BARS_DAILY, BarsQuery.daily(["ABC"], dt.date(2030, 1, 1), dt.date(2030, 1, 3)).model_dump()
    )
    assert [r.partial for r in rows] == [False, True]


async def test_a_dropped_bar_and_a_nulled_greek_reach_on_dropped() -> None:
    seen: list[DroppedEvent] = []
    series = {"series": {"data": [{"timestamp": 1893598200, "close": 1}, {"close": 2}]}}
    garbage = {"options": {"option": {**CHAIN["options"]["option"][0], "greeks": {"mid_iv": 9.0, "delta": 0.5}}}}
    bound, _ = _bind(
        {("GET", "/v1/markets/timesales"): series, ("GET", "/v1/markets/options/chains"): garbage},
        provider=tradier_provider(underlying_price=False),
        on_dropped=seen.append,
    )
    window = {"symbols": ["ABC"], "start": "2030-01-02T14:30:00Z", "end": "2030-01-02T21:00:00Z", "interval_s": 60}
    assert len(await bound.fetch(Capability.BARS_INTRADAY, window)) == 1
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": "2030-01-18"})
    assert (snap.quotes[0].iv, snap.quotes[0].delta) == (None, 0.5)
    assert [(e.capability, e.reason, e.count) for e in seen] == [
        ("bars_intraday", "no_timestamp", 1),
        ("option_chain", "out_of_range:iv", 1),
    ]


async def test_a_nan_on_the_wire_nulls_one_field_and_never_refuses_the_body() -> None:
    """Non-finite prices as bytes on the wire: the bare `NaN` token, and the strings Tradier sends."""
    seen: list[DroppedEvent] = []
    refused: list[ContractViolationEvent] = []
    history = '{"history":{"day":[{"date":"2030-01-01","open":1,"high":2,"low":1,"close":1.5},'
    history += '{"date":"2030-01-02","open":"NaN","high":NaN,"low":"NaN","close":1.75,"volume":10}]}}'
    quotes = '{"quotes":{"quote":{"symbol":"ABC","bid":NaN,"ask":10.5,"last":"Infinity","change":"-inf"}}}'
    option = {**CHAIN["options"]["option"][0], "bid": "NaN", "greeks": {"theta": "nan", "bid_iv": "inf", "delta": 0.5}}
    bound, _ = _bind(
        {
            ("GET", "/v1/markets/history"): httpx.Response(200, text=history),
            ("GET", "/v1/markets/quotes"): httpx.Response(200, text=quotes),
            ("GET", "/v1/markets/options/chains"): {"options": {"option": option}},
        },
        provider=tradier_provider(underlying_price=False),
        on_dropped=seen.append,
        on_contract_violation=refused.append,
    )
    first, last = await bound.fetch(Capability.BARS_DAILY, DAYS.model_dump())
    assert (first.open, first.close) == (Decimal(1), Decimal("1.5"))
    assert (last.open, last.high, last.low, last.close, last.volume) == (None, None, None, Decimal("1.75"), 10)
    (quote,) = await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert (quote.bid, quote.ask, quote.last, quote.change) == (None, Decimal("10.5"), None, None)
    (snap,) = await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": "2030-01-18"})
    contract = snap.quotes[0]
    assert (contract.bid, contract.ask, contract.mid) == (None, Decimal("0.6"), None)
    assert (contract.theta, contract.bid_iv, contract.delta) == (None, None, 0.5)
    assert refused == []
    assert [(e.capability, e.reason, e.count) for e in seen] == [
        ("bars_daily", "out_of_range:high", 1),
        ("bars_daily", "out_of_range:low", 1),
        ("bars_daily", "out_of_range:open", 1),
        ("quotes", "out_of_range:bid", 1),
        ("quotes", "out_of_range:change", 1),
        ("quotes", "out_of_range:last", 1),
        ("option_chain", "out_of_range:bid", 1),
        ("option_chain", "out_of_range:bid_iv", 1),
        ("option_chain", "out_of_range:theta", 1),
    ]


async def test_an_intraday_bar_with_a_nan_keeps_its_other_fields() -> None:
    seen: list[DroppedEvent] = []
    series = '{"series":{"data":{"timestamp":1893598200,"open":1,"high":NaN,"low":1,"close":1,"vwap":NaN}}}'
    bound, _ = _bind({("GET", "/v1/markets/timesales"): httpx.Response(200, text=series)}, on_dropped=seen.append)
    window = {"symbols": ["ABC"], "start": "2030-01-02T14:30:00Z", "end": "2030-01-02T21:00:00Z", "interval_s": 60}
    (bar,) = await bound.fetch(Capability.BARS_INTRADAY, window)
    assert (bar.open, bar.high, bar.low, bar.close, bar.vwap) == (Decimal(1), None, Decimal(1), Decimal(1), None)
    assert sorted(e.reason for e in seen) == ["out_of_range:high", "out_of_range:vwap"]


async def test_a_nan_strike_is_still_drift() -> None:
    """A field a row needs is never nulled: a contract with no usable strike refuses the chain."""
    option = {**CHAIN["options"]["option"][0], "strike": "NaN"}
    bound, _ = _bind(
        {("GET", "/v1/markets/options/chains"): {"options": {"option": option}}},
        provider=tradier_provider(underlying_price=False),
    )
    with pytest.raises(ContractViolation, match="strike"):
        await bound.fetch(Capability.OPTION_CHAIN, {"symbol": "ABC", "expiration": "2030-01-18"})


@pytest.mark.parametrize(
    ("symbols", "listed"),
    [
        (["ZZZQ"], "ZZZQ"),
        (["ZZZQ", "DEFZ"], ["ZZZQ", "DEFZ"]),
        # Tradier lists a name that reads as a number AS a JSON number (live API, 2026-11-26):
        (["20140875"], 20140875),
        (["1.5"], 1.5),
        (["1E5"], 100000.0),
        (["0"], 0),
        (["20140875", "000660"], [20140875, "000660"]),
    ],
    ids=["one", "every-one-of-two", "an-integer", "a-decimal", "an-exponent", "zero", "a-number-beside-text"],
)
async def test_every_symbol_unmatched_is_a_dead_symbol_and_a_chain_falls_through(
    symbols: list[str], listed: object
) -> None:
    """Tradier's `unmatched_symbols` is the vendor saying it knows no such symbol (spec invariant 6)."""
    dead = httpx.Response(200, json={"quotes": {"unmatched_symbols": {"symbol": listed}}})
    bound, _ = _bind({("GET", "/v1/markets/quotes"): dead}, retry=NO_RETRY)
    with pytest.raises(DeadSymbol) as info:
        await bound.fetch(Capability.QUOTES, {"symbols": symbols})
    assert info.value.symbol == ",".join(symbols) and info.value.provider == "tradier"
    primary, requests = _bind({("GET", "/v1/markets/quotes"): dead})  # the default policy: still one request
    served = {"quotes": {"quote": [{"symbol": s, "last": 1} for s in symbols]}}
    backup, _ = _bind({("GET", "/v1/markets/quotes"): served}, provider=tradier_provider(name="tradier_backup"))
    result = await FallbackChain(Capability.QUOTES, [primary, backup]).fetch({"symbols": symbols})
    assert [f.reason for f in result.failures] == ["dead_symbol"] and len(requests) == 1  # never retried


async def test_quota_headers_become_a_quota_event() -> None:
    seen: list[QuotaEvent] = []
    answer = httpx.Response(200, json=QUOTE, headers=LIMITS)
    bound, _ = _bind({("GET", "/v1/markets/quotes"): answer}, on_quota=seen.append)
    await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert seen == [
        QuotaEvent(
            provider="tradier",
            allowed=120,
            used=7,
            available=113,
            resets_at=dt.datetime(2030, 1, 2, 15, 1, tzinfo=dt.UTC),
            endpoint="/v1/markets/quotes",
            refused=False,
            category="market",
        )
    ]


class _Recording:
    """A `Budget` that grants every permit and keeps what the vendor reported."""

    def __init__(self) -> None:
        self.seen: list[QuotaEvent] = []

    async def acquire(self, weight: int = 1) -> float:
        return 0.0

    def observe(self, quota: QuotaEvent) -> None:
        self.seen.append(quota)


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"X-Ratelimit-Expiry": "1893596460000"}, "Quota Violation"),  # the reset, and no count
        ({}, "Quota Violation: Expires 1893596460000"),  # no header at all: the body's reset
    ],
    ids=["expiry-header-only", "no-headers"],
)
async def test_a_quota_refusal_without_a_count_still_reaches_the_budget_as_a_refusal(
    headers: dict[str, str], body: str
) -> None:
    budget, seen = _Recording(), []
    client, _ = replay_client({("GET", "/v1/markets/quotes"): httpx.Response(400, headers=headers, text=body)})
    bound = TRADIER.bind(
        credentials={"token": TOKEN},
        client=client,
        budget=budget,
        retry=NO_RETRY,
        hooks=Hooks(on_quota=seen.append),
        clock=lambda: T0,
    )
    with pytest.raises(RateLimited):
        await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    (event,) = budget.seen
    assert seen == [event]
    assert (event.refused, event.available, event.allowed, event.category) == (True, 0, None, "market")
    assert event.resets_at == dt.datetime(2030, 1, 2, 15, 1, tzinfo=dt.UTC)


async def test_an_ordinary_400_and_a_200_without_headers_report_no_quota() -> None:
    budget = _Recording()
    routes = {("GET", "/v1/markets/quotes"): [httpx.Response(400, text="Invalid Parameter"), QUOTE]}
    client, _ = replay_client(routes)
    bound = TRADIER.bind(credentials={"token": TOKEN}, client=client, budget=budget, retry=NO_RETRY)
    with pytest.raises(VendorError):
        await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert budget.seen == []


async def test_a_counted_200_reaches_the_budget_too() -> None:
    budget = _Recording()
    client, _ = replay_client({("GET", "/v1/markets/quotes"): httpx.Response(200, json=QUOTE, headers=LIMITS)})
    await TRADIER.bind(credentials={"token": TOKEN}, client=client, budget=budget, clock=lambda: T0).fetch(
        Capability.QUOTES, {"symbols": ["ABC"]}
    )
    assert [(e.refused, e.available, e.category) for e in budget.seen] == [(False, 113, "market")]


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("/v1/markets/quotes", "market"),
        ("/v1/markets/events/session", "market"),
        ("/v1/accounts/ABC123/orders", "trading"),
        ("/v1/accounts/ABC123/balances", "standard"),
        ("/v1/user/profile", "standard"),
    ],
)
def test_the_quota_category_is_tradier_s_bucket(path: str, category: str) -> None:
    assert quota_category(path) == category


async def test_absent_or_garbled_quota_headers() -> None:
    seen: list[QuotaEvent] = []
    garbled = httpx.Response(200, json=QUOTE, headers={"X-Ratelimit-Allowed": "lots", "X-Ratelimit-Available": "3"})
    bound, _ = _bind({("GET", "/v1/markets/quotes"): [httpx.Response(200, json=QUOTE), garbled]}, on_quota=seen.append)
    await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert seen == []
    await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert [(e.allowed, e.available, e.used, e.resets_at) for e in seen] == [(None, 3, None, None)]


async def test_a_negative_quota_count_is_no_count_not_a_failed_fetch() -> None:
    """A negative header is garbage: that count is None (unknown), and the fetch still answers
    (the shared QuotaReading refuses a negative count, so passing it through would raise)."""
    seen: list[QuotaEvent] = []
    negative = httpx.Response(
        200, json=QUOTE, headers={"X-Ratelimit-Allowed": "120", "X-Ratelimit-Used": "-4", "X-Ratelimit-Available": "-1"}
    )
    bound, _ = _bind({("GET", "/v1/markets/quotes"): [negative]}, on_quota=seen.append)
    assert len(await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})) == 1
    assert [(e.allowed, e.used, e.available) for e in seen] == [(120, None, None)]


class TestQuotaViolation:
    """Tradier's over-limit answer is a 400 with `Quota Violation`, never a 429 (both directions)."""

    async def test_the_recorded_refusal_is_rate_limited_with_the_window_s_wait(self) -> None:
        bound, _ = _bind({("GET", "/v1/markets/quotes"): _quota_refusal(3.0)}, retry=NO_RETRY)
        with pytest.raises(RateLimited) as info:
            await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
        assert info.value.status == 400
        assert info.value.retry_after_s == pytest.approx(3.0, abs=0.5)

    async def test_the_default_policy_waits_the_window_out_and_retries(self) -> None:
        failed: list[AttemptFailedEvent] = []
        routes = {("GET", "/v1/markets/quotes"): [_quota_refusal(3.0), QUOTE]}
        bound, requests = _bind(routes, on_attempt_failed=failed.append)
        assert len(await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})) == 1
        assert len(requests) == 2 and [(f.status, f.error) for f in failed] == [(400, "RateLimited")]
        assert RETRY.backoff(RateLimited("tradier", "q", 400, 3.0)) == 3.0
        assert RETRY.backoff(RateLimited("tradier", "q", 400, 600.0)) == WINDOW_S

    async def test_a_chain_records_the_tier_as_rate_limited(self) -> None:
        primary, _ = _bind({("GET", "/v1/markets/quotes"): _quota_refusal(3.0)}, retry=NO_RETRY)
        backup, _ = _bind({("GET", "/v1/markets/quotes"): QUOTE}, provider=tradier_provider(name="tradier_backup"))
        result = await FallbackChain(Capability.QUOTES, [primary, backup]).fetch({"symbols": ["ABC"]})
        assert result.provider == "tradier_backup" and [f.reason for f in result.failures] == ["rate_limited"]

    async def test_an_ordinary_400_is_a_vendor_error_not_rate_limited(self) -> None:
        bound, _ = _bind({("GET", "/v1/markets/quotes"): httpx.Response(400, text="Invalid Parameter: symbols")})
        with pytest.raises(VendorError) as info:
            await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
        assert not isinstance(info.value, RateLimited) and info.value.status == 400

    def test_a_200_is_never_inspected_into_a_refusal(self) -> None:
        assert quota_violation(httpx.Response(200, text="Quota Violation: Expires 1893596460000"), T0) is None
        assert quota_violation(httpx.Response(429, text="Quota Violation"), T0) is None

    @pytest.mark.parametrize(
        ("headers", "body", "want"),
        [
            ({"X-Ratelimit-Expiry": "1000003000"}, "Quota Violation", 3.0),
            ({}, "Quota Violation: Expires 1000002500", 2.5),  # epoch ms in the body alone
            ({"X-Ratelimit-Expiry": "999999000"}, "Quota Violation", MIN_REFUSAL_WAIT_S),  # just reset: the floor
            ({"X-Ratelimit-Expiry": "1000000000"}, "Quota Violation", MIN_REFUSAL_WAIT_S),  # resets now: the floor
            ({"X-Ratelimit-Expiry": "1000000400"}, "Quota Violation", MIN_REFUSAL_WAIT_S),  # 0.4 s: the floor
            ({"X-Ratelimit-Expiry": "1000120000"}, "Quota Violation", 120.0),  # the far edge, believed
            ({}, "Quota Violation", WINDOW_S),  # no stated reset: a whole window, never zero
            ({"X-Ratelimit-Expiry": "soon"}, "Quota Violation", WINDOW_S),  # garbage
            ({"X-Ratelimit-Expiry": "99999999999999999"}, "Quota Violation", WINDOW_S),  # 17 digits
            ({}, "Quota Violation: Expires 9999999999999999", WINDOW_S),  # 16 digits in the body
            ({"X-Ratelimit-Expiry": "1000003"}, "Quota Violation", WINDOW_S),  # seconds, not ms
            ({"X-Ratelimit-Expiry": "999940000"}, "Quota Violation", WINDOW_S),  # a minute gone
            ({"X-Ratelimit-Expiry": "1000120001"}, "Quota Violation", WINDOW_S),  # past the far edge
            ({"X-Ratelimit-Expiry": "-5"}, "Quota Violation", WINDOW_S),
        ],
    )
    def test_the_wait_comes_from_the_header_then_the_body_then_the_window(
        self, headers: dict[str, str], body: str, want: float
    ) -> None:
        got = quota_violation(httpx.Response(400, headers=headers, text=body), EPOCH_1M)
        assert got == pytest.approx(want)

    @pytest.mark.parametrize(
        "expiry",
        ["99999999999999999", "1893596460", "1893596340000", "soon"],
        ids=["17-digit", "10-digit-seconds", "past", "garbage"],
    )
    async def test_an_unbelievable_reset_never_loses_the_refusal(self, expiry: str) -> None:
        """Out-of-range Expiry: still RateLimited for a whole window, and still ONE refusal event
        whose reset is a window from now (never 1970, never dropped by a raising observer)."""
        budget, seen = _Recording(), []
        answer = httpx.Response(400, headers={"X-Ratelimit-Expiry": expiry}, text="Quota Violation")
        client, _ = replay_client({("GET", "/v1/markets/quotes"): answer})
        bound = TRADIER.bind(
            credentials={"token": TOKEN},
            client=client,
            budget=budget,
            retry=NO_RETRY,
            hooks=Hooks(on_quota=seen.append),
            clock=lambda: T0,
        )
        with pytest.raises(RateLimited) as info:
            await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
        assert info.value.retry_after_s == WINDOW_S
        assert seen == budget.seen and len(seen) == 1
        assert (seen[0].refused, seen[0].available) == (True, 0)
        assert seen[0].resets_at == T0 + dt.timedelta(seconds=WINDOW_S)

    async def test_a_just_passed_reset_waits_the_floor_and_the_event_says_so(self) -> None:
        budget = _Recording()
        expiry = str(int(T0.timestamp() * 1000) - 2_000)  # reset two seconds ago: believable, passed
        answer = httpx.Response(400, headers={"X-Ratelimit-Expiry": expiry}, text="Quota Violation")
        client, _ = replay_client({("GET", "/v1/markets/quotes"): answer})
        bound = TRADIER.bind(
            credentials={"token": TOKEN}, client=client, budget=budget, retry=NO_RETRY, clock=lambda: T0
        )
        with pytest.raises(RateLimited) as info:
            await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
        assert info.value.retry_after_s == MIN_REFUSAL_WAIT_S
        assert [e.resets_at for e in budget.seen] == [T0 + dt.timedelta(seconds=MIN_REFUSAL_WAIT_S)]

    async def test_a_counted_answer_with_an_unbelievable_reset_states_none(self) -> None:
        seen: list[QuotaEvent] = []
        answer = httpx.Response(200, json=QUOTE, headers={**LIMITS, "X-Ratelimit-Expiry": "99999999999999999"})
        bound, _ = _bind({("GET", "/v1/markets/quotes"): answer}, on_quota=seen.append)
        await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
        assert [(e.available, e.resets_at, e.refused) for e in seen] == [(113, None, False)]

    def test_believable_reset_is_the_stated_one_inside_the_range_else_none(self) -> None:
        assert believable_reset(None, T0) is None
        assert believable_reset(int(T0.timestamp() * 1000) + 55_000, T0) == T0 + dt.timedelta(seconds=55)
        assert believable_reset(int(T0.timestamp() * 1000) - 5_000, T0) == T0  # already reset: now
        assert believable_reset(int(T0.timestamp() * 1000) + int(EXPIRY_AHEAD_S * 1000) + 1, T0) is None
        assert believable_reset(int(T0.timestamp() * 1000) - int(EXPIRY_PAST_S * 1000), T0) is None


async def test_a_plain_429_and_a_503() -> None:
    bound, requests = _bind({("GET", "/v1/markets/quotes"): httpx.Response(429, headers={"Retry-After": "1"})})
    with pytest.raises(VendorError) as err:
        await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert err.value.status == 429 and len(requests) == 1

    bound, requests = _bind({("GET", "/v1/markets/quotes"): [httpx.Response(503), QUOTE]})
    assert len(await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})) == 1
    assert len(requests) == 2


async def test_drift_reaches_the_contract_violation_hook() -> None:
    seen: list[ContractViolationEvent] = []
    bound, _ = _bind(
        {("GET", "/v1/markets/quotes"): {"quotes": {"quote": {"ticker": "ABC"}}}}, on_contract_violation=seen.append
    )
    with pytest.raises(Exception, match="symbol"):
        await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert [(e.provider, e.capability) for e in seen] == [("tradier", "quotes")]


async def test_an_empty_chain_falls_through_to_the_next_tier() -> None:
    no_spot = tradier_provider(underlying_price=False)
    primary, _ = _bind({("GET", "/v1/markets/options/chains"): {"options": None}}, provider=no_spot)
    backup, _ = _bind(
        {("GET", "/v1/markets/options/chains"): CHAIN},
        provider=tradier_provider(name="tradier_backup", underlying_price=False),
    )
    result = await FallbackChain(Capability.OPTION_CHAIN, [primary, backup]).fetch(
        {"symbol": "ABC", "expiration": "2030-01-18"}
    )
    assert (result.tier, result.provider) == (1, "tradier_backup")
    assert [f.reason for f in result.failures] == ["empty"]


def test_provider_defaults() -> None:
    assert TRADIER.name == "tradier" and TRADIER.credential_names == ("token",)
    assert TRADIER.rates == RATES and TRADIER.retry == RETRY
    assert 429 not in RETRY.retry_statuses and RETRY.retry_quota_refusals and RETRY.timeout > WINDOW_S
    assert TRADIER.throttle is quota_violation and TRADIER.redirect_hosts == frozenset()
    assert set(TRADIER.has) == {
        Capability.QUOTES,
        Capability.OPTION_EXPIRATIONS,
        Capability.OPTION_CHAIN,
        Capability.BARS_INTRADAY,
        Capability.BARS_DAILY,
    }
    assert TRADIER.fetcher(Capability.BARS_DAILY).basis is Adjustment.SPLIT
    assert TRADIER.fetcher(Capability.BARS_INTRADAY).basis is Adjustment.RAW
    assert TRADIER.fetcher(Capability.QUOTES).supports_stream()
    sandbox = tradier_provider(name="tradier_sandbox", base_url=SANDBOX_URL)
    assert "sandbox" in sandbox.description
    assert sandbox.fetcher(Capability.QUOTES).base_url == SANDBOX_URL  # type: ignore[attr-defined]


async def test_sandbox_requests_go_to_the_sandbox_host() -> None:
    bound, requests = _bind(
        {("GET", "/v1/markets/quotes"): QUOTE}, provider=tradier_provider(name="tradier_sandbox", base_url=SANDBOX_URL)
    )
    await bound.fetch(Capability.QUOTES, {"symbols": ["ABC"]})
    assert requests[0].url.host == "sandbox.tradier.com"


def test_the_installed_entry_point_registers_tradier() -> None:
    registry = load_registry(pin="tradier")
    assert registry.get("tradier") is TRADIER


def test_the_hook_registers_exactly_the_production_provider() -> None:
    got: list[object] = []
    register_providers(got.append)
    assert got == [TRADIER]
