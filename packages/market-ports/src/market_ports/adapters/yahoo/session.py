"""The curl_cffi session every yfinance request of this adapter goes through, and what it saw.

yfinance 1.8 SWALLOWS a failed chart request inside `history()` (`scrapers/history.py`: every
exception is logged and an empty frame returned, unless the process-global
`yf.config.debug.hide_exceptions` is False; the per-call `raise_errors=` is deprecated in favour
of that global). So an empty frame alone cannot tell "Yahoo has no bars" from "Yahoo was never
reached". The adapter does not flip the global (it would change every other yfinance caller in
the process); it watches the wire instead, per call:

- `MeteredSession` subclasses curl_cffi's `Session` (the type yfinance accepts) and reports every
  request to the `CallObserver` installed for the current call.
- Before each request the observer takes one permit from the bound provider's budget, so the
  budget counts REAL requests (cookie, crumb, timezone probe, chart, repair re-fetches), not
  `history()` calls.
- Each chart response is recorded as a WINDOW request (it carries `period1`: the bars asked for)
  or a PROBE (the timezone / metadata look-ups, `range=`), and whether its body is Yahoo's chart
  JSON at all. Evidence that a window is genuinely empty is a window request Yahoo answered with
  chart JSON (2xx, or a 404 naming the symbol unknown), or a probe it answered 404 (no such
  symbol). A probe's 200 is NOT evidence about the window: yfinance probes the timezone before it
  asks for bars, so "probe answered, bars request failed" must stay blind.

yfinance keeps ONE process-wide session: `YfData` is a singleton and `Ticker(session=)` swaps
the session (and so the cookie and crumb obtained through it) for the whole process. The adapter
therefore serialises its calls on a module lock and, around each one, swaps its own state in and
yfinance's back out (`SessionSwap`), so after a call the process's other yfinance users find the
session, cookie and crumb they had. What it cannot prevent: another thread of the same process
calling yfinance DURING an adapter call goes through the adapter's session for that call.
"""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from market_ports.adapters._util import require_extra

__all__ = [
    "API_PATHS",
    "CHART_PATH",
    "VENDOR_MODULES",
    "YF_LOCK",
    "Answer",
    "ApiAnswer",
    "CallObserver",
    "SessionSwap",
    "import_vendor",
    "loop_lock",
    "metered_session",
    "observing",
    "permit_from",
]

#: The Yahoo endpoint `history()` reads (bars and the timezone probe alike).
CHART_PATH = "/v8/finance/chart/"

#: The other Yahoo endpoints a fetcher reads, by the name an `ApiAnswer` records: the
#: fundamentals summary (`Ticker.info`) and the earnings-calendar page (`get_earnings_dates`).
API_PATHS: Mapping[str, str] = MappingProxyType(
    {
        "quoteSummary": "/v10/finance/quoteSummary/",
        "quote": "/v7/finance/quote",
        "earnings": "/calendar/earnings",
    }
)

#: yfinance swaps one process-wide session; one adapter call at a time installs its observer.
YF_LOCK = threading.Lock()

_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def loop_lock() -> asyncio.Lock:
    """This event loop's queue in front of `YF_LOCK`.

    Taken BEFORE a call goes to a worker thread, so calls waiting their turn wait on the loop and
    hold no thread: without it each would pin a default-executor thread blocked on `YF_LOCK`, and
    a burst would exhaust the executor every other `to_thread` in the process shares. One lock per
    loop (an `asyncio.Lock` belongs to the loop it is first used on); `YF_LOCK` still serialises
    calls across loops and threads.
    """
    loop = asyncio.get_running_loop()
    lock = _LOOP_LOCKS.get(loop)
    if lock is None:
        lock = _LOOP_LOCKS[loop] = asyncio.Lock()
    return lock


#: Every vendor module the adapter reaches. A process's first `import yfinance` runs pandas,
#: numpy and curl_cffi's module trees: seconds of work that would stall the event loop if done
#: on it, so `import_vendor` does it on a worker thread before any adapter code touches them.
VENDOR_MODULES = ("yfinance", "yfinance.exceptions", "yfinance.data", "yfinance.cache", "curl_cffi.requests")

_IMPORT_LOCK = threading.Lock()
_IMPORTED = threading.Event()


def _import_vendor() -> None:
    with _IMPORT_LOCK:  # concurrent cold callers wait here, on their worker threads, and import once
        if _IMPORTED.is_set():
            return
        for module in VENDOR_MODULES:
            require_extra(module, "yfinance")
        _IMPORTED.set()


async def import_vendor() -> None:
    """Import `VENDOR_MODULES` once per process, on a worker thread, so the loop keeps running.

    Every async entry point of the adapter awaits this before its first `require_extra`; once it
    has returned, those are dict lookups. A missing extra raises its `ImportError` here and is
    tried again on the next call.

    Raises:
        ImportError: the `yfinance` extra is not installed.
    """
    if not _IMPORTED.is_set():
        await asyncio.to_thread(_import_vendor)


@dataclass(frozen=True, slots=True)
class Answer:
    """One chart response.

    Attributes:
        window: the request asked for a bar window (`period1`), not a timezone/metadata probe.
        status: its HTTP status.
        chart: its body parsed as Yahoo's chart JSON (`{"chart": ...}`).
    """

    window: bool
    status: int
    chart: bool

    @property
    def evidence(self) -> bool:
        """Whether this answer shows the window is genuinely empty (or the symbol unknown)."""
        if not self.chart:
            return False
        if self.window:
            return 200 <= self.status < 300 or self.status == 404
        return self.status == 404

    @property
    def bad(self) -> bool:
        """A refusal or a body that is not chart JSON (Yahoo down, a captive portal, a 5xx)."""
        return not self.chart or not (200 <= self.status < 300 or self.status == 404)


@dataclass(frozen=True, slots=True)
class ApiAnswer:
    """One response from a non-chart endpoint in `API_PATHS`.

    Attributes:
        api: the `API_PATHS` key the URL matched.
        status: its HTTP status.
    """

    api: str
    status: int

    @property
    def ok(self) -> bool:
        """A 2xx: Yahoo answered the question."""
        return 200 <= self.status < 300


@dataclass
class CallObserver:
    """What one fetch's yfinance calls sent and got back.

    Attributes:
        permit: takes one budget permit; called on the worker thread before every request.
        answers: every chart response, in order.
        api: every response from an `API_PATHS` endpoint, in order.
        failures: the exception class name of every request that raised, in order.
        refused: an exception `permit` raised (a `BudgetExhausted`), re-raised after the call.
        requests: how many requests were attempted.
    """

    permit: Callable[[], None] = lambda: None
    answers: list[Answer] = field(default_factory=list)
    api: list[ApiAnswer] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    refused: BaseException | None = None
    requests: int = 0

    def before(self) -> None:
        """Count the request and take its permit (a refusal is kept and re-raised)."""
        self.requests += 1
        try:
            self.permit()
        except BaseException as exc:
            self.refused = exc
            raise

    def answered(self, url: str, params: Any, response: Any) -> None:
        """Record a chart or `API_PATHS` response (the cookie and crumb are not evidence)."""
        if CHART_PATH not in url:
            name = next((k for k, path in API_PATHS.items() if path in url), None)
            if name is not None:
                self.api.append(ApiAnswer(name, int(response.status_code)))
            return
        window = isinstance(params, Mapping) and "period1" in params
        self.answers.append(Answer(window, int(response.status_code), _is_chart(response)))

    def failed(self, exc: BaseException) -> None:
        """Record a request that raised."""
        self.failures.append(type(exc).__name__)

    def mark(self) -> tuple[int, int]:
        """A position to read what happened after it (`since`)."""
        return len(self.answers), len(self.failures)

    def since(self, mark: tuple[int, int]) -> tuple[list[Answer], list[str]]:
        """The chart answers and failures recorded after `mark`."""
        return self.answers[mark[0] :], self.failures[mark[1] :]


def _is_chart(response: Any) -> bool:
    try:
        body = response.json()
    except Exception:
        return False
    return isinstance(body, Mapping) and "chart" in body


class _Holder(threading.local):
    observer: CallObserver | None = None


_current = _Holder()


def permit_from(loop: asyncio.AbstractEventLoop, acquire: Callable[[], Any]) -> Callable[[], None]:
    """A worker-thread callable that waits on the event loop for one budget permit."""

    def take() -> None:
        asyncio.run_coroutine_threadsafe(acquire(), loop).result()

    return take


class observing:
    """Install `observer` for requests made on this thread while the block runs."""

    def __init__(self, observer: CallObserver) -> None:
        self._observer = observer

    def __enter__(self) -> CallObserver:
        _current.observer = self._observer
        return self._observer

    def __exit__(self, *_: object) -> None:
        _current.observer = None


def metered_session(*, proxy: str | None = None) -> Any:
    """A curl_cffi `Session` (impersonating Chrome, as yfinance's own) that reports to the observer.

    Args:
        proxy: send every request through this proxy URL.
    """
    requests = require_extra("curl_cffi.requests", "yfinance")

    class MeteredSession(requests.Session):  # type: ignore[misc, name-defined]
        def request(self, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
            obs = _current.observer
            if obs is not None:
                obs.before()
            try:
                response = super().request(method, url, *args, **kwargs)
            except BaseException as exc:
                if obs is not None:
                    obs.failed(exc)
                raise
            if obs is not None:
                obs.answered(url, kwargs.get("params"), response)
            return response

    kwargs: dict[str, Any] = {"impersonate": "chrome"}
    if proxy is not None:
        kwargs["proxy"] = proxy
    return MeteredSession(**kwargs)


#: The `YfData` attributes one call changes and `SessionSwap` puts back: the session
#: `Ticker(session=)` installs, and the cookie and crumb yfinance obtained through it.
_YF_STATE = ("_session", "_cookie", "_crumb", "_cookie_strategy")


class SessionSwap:
    """yfinance's process-wide `YfData` state, swapped to this adapter's for one call and back.

    One per fetcher (it keeps the adapter's own cookie and crumb between calls, so they stay
    matched to its session). Use under `YF_LOCK`. An attribute missing after a yfinance upgrade
    raises `AttributeError`: a bug to see, not a state to skip restoring.
    """

    def __init__(self) -> None:
        self._ours: dict[str, Any] | None = None

    @contextmanager
    def around(self) -> Iterator[None]:
        """Install this adapter's last state (if any) for the block; restore yfinance's after it."""
        data = require_extra("yfinance.data", "yfinance")
        shared = data.YfData()  # the singleton (built with yfinance's own default if none yet)
        with shared._cookie_lock:
            theirs = {k: getattr(shared, k) for k in _YF_STATE}
            if self._ours is not None:
                for k, v in self._ours.items():
                    setattr(shared, k, v)
        try:
            yield
        finally:
            with shared._cookie_lock:
                self._ours = {k: getattr(shared, k) for k in _YF_STATE}
                for k, v in theirs.items():
                    setattr(shared, k, v)
