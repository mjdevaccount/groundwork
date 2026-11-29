"""The Tradier `Provider`, its quota observer, and the plugin hook that registers it.

Credential: `token` (a Tradier API access token; production and sandbox tokens differ).

Defaults, each overridable at `Provider` construction or `bind`:

- **Budget**: 120 requests per minute per process (Tradier's published market-data limit).
  Pass a shared `Budget` to `bind` when several processes spend one token.
- **Quota refusals**: Tradier answers an over-limit request with HTTP **400** and a body
  containing `Quota Violation` (never a 429; per Tradier's rate-limit documentation).
  `quota_violation` recognises it, so it is `RateLimited` with the wait until the window's
  `X-Ratelimit-Expiry` (epoch milliseconds), not a generic 400. A reset outside the window's
  plausible range is treated as unstated: a whole window. An ordinary 400 stays a `VendorError`.
- **Retries**: transport failures and 5xx, and a quota refusal once its window has reset (the
  wait is the vendor's, capped at `retry_after_max`; the window is one minute).
- **Quota telemetry**: every response's `X-Ratelimit-Allowed/-Used/-Available/-Expiry` headers,
  and every quota refusal, become a `QuotaEvent` for the hooks and the budget (endpoint path and
  Tradier's quota category only, never the query string or a header value).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Literal

import httpx
from pyrate_limiter import Duration, Rate

from market_ports.adapters.tradier.bars import TradierHistory, TradierTimesales
from market_ports.adapters.tradier.rest import (
    PRODUCTION_URL,
    SANDBOX_URL,
    TradierChain,
    TradierExpirations,
    TradierQuotes,
)
from market_ports.adapters.tradier.stream import STREAM_URL, Connect
from market_ports.capabilities import Capability
from market_ports.hooks import QuotaEvent
from market_ports.http import FetchContext, RetryPolicy
from market_ports.provider import Provider
from market_ports.registry import hookimpl
from market_ports.time import SessionCalendar

__all__ = [
    "EXPIRY_AHEAD_S",
    "EXPIRY_PAST_S",
    "MIN_REFUSAL_WAIT_S",
    "RATES",
    "RETRY",
    "TRADIER",
    "WINDOW_S",
    "believable_reset",
    "observe_quota",
    "quota_category",
    "quota_violation",
    "register_providers",
    "tradier_provider",
]

#: Tradier's published market-data budget, per token.
RATES = (Rate(120, Duration.MINUTE),)
#: Tradier's quota window: fixed, one minute from its first request.
WINDOW_S = 60.0
#: Transport errors and 5xx retried; a quota refusal retried once its window resets. A plain 429
#: (Tradier documents none) is not retried.
RETRY = RetryPolicy(retry_statuses=frozenset({500, 502, 503, 504}), retry_after_max=WINDOW_S, timeout=90.0)
_EXPIRES = re.compile(rb"Expires\D{0,3}(\d{10,16})")
#: How far before now a stated reset may lie and still be believed (clock skew, a window that
#: reset while the answer was in flight).
EXPIRY_PAST_S = 60.0
#: How far after now a stated reset may lie: one window, plus skew.
EXPIRY_AHEAD_S = 2 * WINDOW_S
#: The shortest wait a quota refusal imposes. A reset that has just passed (or passes while the
#: answer is in flight) would otherwise read as 0.0 and retry at once, into a window the vendor
#: may not have reopened yet.
MIN_REFUSAL_WAIT_S = 1.0


def _int(v: str | None) -> int | None:
    """A header's non-negative integer; None when absent, unparsable or negative (no such count)."""
    try:
        n = int(v) if v is not None else None
    except ValueError:
        return None
    return n if n is None or n >= 0 else None


def _stated_expiry(response: httpx.Response, refused: bool) -> int | None:
    """`X-Ratelimit-Expiry` (epoch ms), else, on a refusal, the body's `Expires <epoch ms>`."""
    expiry = _int(response.headers.get("X-Ratelimit-Expiry"))
    if expiry is None and refused and (m := _EXPIRES.search(response.content)) is not None:
        expiry = int(m.group(1))
    return expiry


def believable_reset(expiry_ms: int | None, now: dt.datetime) -> dt.datetime | None:
    """The reset a stated `Expiry` (epoch ms) names, or None when it cannot be Tradier's window.

    Tradier's window is one minute, so a reset is believed only inside
    `(now - EXPIRY_PAST_S, now + EXPIRY_AHEAD_S]`. Anything else (seconds sent where milliseconds
    belong, which lands in 1970; a value past the platform's range; a reset long gone) is a unit
    or parse error, and is treated as unstated. A believable reset already passed is `now`.
    """
    if expiry_ms is None:
        return None
    stamp = expiry_ms / 1000
    t = now.timestamp()
    if not t - EXPIRY_PAST_S < stamp <= t + EXPIRY_AHEAD_S:
        return None
    return max(now, dt.datetime.fromtimestamp(stamp, dt.UTC))


def _refused(response: httpx.Response) -> bool:
    return response.status_code == 400 and b"Quota Violation" in response.content


def quota_violation(response: httpx.Response, now: dt.datetime) -> float | None:
    """Tradier's quota refusal -> seconds until its window resets; None for any other response.

    A refusal is a 400 whose body contains `Quota Violation`. The reset is `X-Ratelimit-Expiry`
    (epoch ms), else the `Expires <epoch ms>` in the body, when `believable_reset` accepts it;
    otherwise (absent, garbled, out of range) a whole `WINDOW_S`. Never less than
    `MIN_REFUSAL_WAIT_S`, never skipped.
    """
    if not _refused(response):
        return None
    reset = believable_reset(_stated_expiry(response, refused=True), now)
    return WINDOW_S if reset is None else max(MIN_REFUSAL_WAIT_S, (reset - now).total_seconds())


def quota_category(path: str) -> str:
    """The Tradier quota bucket a request path draws on: `market`, `trading` or `standard`.

    Tradier meters market data (`/markets/...`), order entry (`.../orders`) and everything else
    (account, user, watchlist) in separate windows; a refusal in one says nothing of the others.
    """
    if "/markets/" in path or path.endswith("/markets"):
        return "market"
    if "/orders" in path:
        return "trading"
    return "standard"


def observe_quota(ctx: FetchContext, response: httpx.Response) -> None:
    """Report Tradier's quota on every response that states it, and on every quota refusal.

    The `X-Ratelimit-*` headers become a `QuotaEvent` for the hooks AND the budget
    (`FetchContext.report_quota`). A 400 `Quota Violation` is ALWAYS a refusal event
    (`refused=True`), headers or not: `available` is 0 when the vendor did not count, and
    `resets_at` is the stated reset when `believable_reset` accepts it, else a whole `WINDOW_S`
    from now (the same wait `quota_violation` imposes). A counted answer with an unbelievable
    reset reports `resets_at=None`. Silent for a response that neither counts nor refuses.
    """
    h = response.headers
    allowed, available = _int(h.get("X-Ratelimit-Allowed")), _int(h.get("X-Ratelimit-Available"))
    refused = _refused(response)
    if allowed is None and available is None and not refused:
        return
    now = ctx.clock()
    resets_at = believable_reset(_stated_expiry(response, refused), now)
    if refused:
        wait = WINDOW_S if resets_at is None else max(MIN_REFUSAL_WAIT_S, (resets_at - now).total_seconds())
        resets_at = now + dt.timedelta(seconds=wait)  # the same wait `quota_violation` imposes
    path = response.request.url.path
    ctx.report_quota(
        QuotaEvent(
            provider=ctx.provider,
            allowed=allowed,
            used=_int(h.get("X-Ratelimit-Used")),
            available=0 if refused and available is None else available,
            resets_at=resets_at,
            endpoint=path,
            refused=refused,
            category=quota_category(path),
        )
    )


def tradier_provider(
    *,
    name: str = "tradier",
    base_url: str = PRODUCTION_URL,
    stream_url: str = STREAM_URL,
    connect: Connect | None = None,
    rates: tuple[Rate, ...] = RATES,
    retry: RetryPolicy = RETRY,
    session_filter: Literal["open", "all"] = "open",
    underlying_price: bool = True,
    include_all_roots: bool = True,
    calendar: SessionCalendar | None = None,
) -> Provider:
    """A Tradier provider against `base_url` (`SANDBOX_URL` for the sandbox).

    Serves `QUOTES` (REST and stream), `OPTION_EXPIRATIONS`, `OPTION_CHAIN`, `BARS_INTRADAY`
    (timesales, `Adjustment.RAW`) and `BARS_DAILY` (history, `Adjustment.SPLIT`).

    Args:
        name: the provider name (`Row.source`).
        base_url: the REST root.
        stream_url: the market-events socket URL.
        connect: opens a socket (default: `websockets`).
        rates: the per-process budget.
        retry: the retry policy.
        session_filter: timesales `open` (regular hours) or `all` (extended hours too).
        underlying_price: quote the underlying with each chain (one more request).
        include_all_roots: list and pick expirations across non-standard roots.
        calendar: the exchange's session calendar; a daily bar is `partial` until its real close
            (an early close included). None takes every close as 16:00 New York.
    """
    return Provider(
        name=name,
        credential_names=("token",),
        has={
            Capability.QUOTES: TradierQuotes(base_url, stream_url=stream_url, connect=connect),
            Capability.OPTION_EXPIRATIONS: TradierExpirations(base_url, include_all_roots=include_all_roots),
            Capability.OPTION_CHAIN: TradierChain(
                base_url, underlying_price=underlying_price, include_all_roots=include_all_roots
            ),
            Capability.BARS_INTRADAY: TradierTimesales(base_url, session_filter=session_filter),
            Capability.BARS_DAILY: TradierHistory(base_url, calendar=calendar),
        },
        rates=rates,
        retry=retry,
        observe=observe_quota,
        throttle=quota_violation,
        description=f"Tradier market data ({'sandbox' if base_url == SANDBOX_URL else base_url})",
    )


#: The production provider, as the plugin registers it.
TRADIER = tradier_provider()


@hookimpl
def register_providers(register: Any) -> None:
    """Register `TRADIER` (entry point `market_ports` -> `tradier`)."""
    register(TRADIER)
