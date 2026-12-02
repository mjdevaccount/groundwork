"""The ntfy push transport: a `Transport` (`notify.pipeline`) that posts to an ntfy server. Extra `[http]`.

One HTTP POST to ``{base_url}/{topic}`` (docs.ntfy.sh/publish): Title, Priority, Tags, Click and
Actions headers, the body as UTF-8. No SDK and no key: a topic's name is its auth.

Tiers, read through the consumer's `NtfyPolicy` (`notify.policy`, the one decision every sender
shares):

- ``p1`` wakes someone: its own topic (`topic_urgent`, default ``<topic>-p1``), priority 5.
- ``p2`` posts now, unless the policy holds it: the night window defers it to the night spool, the
  publisher's daily cap or the quota reserve turns it into a digest line.
- ``p3`` is a digest line, never a push.

A push the network refused (connect, DNS, timeout) or the server 5xx'd is written to the
undelivered spool for a drain to re-send (`notify.spool` is that file contract). A 4xx -- including
429, the spent quota -- answers the same way twice and is FAILED, not spooled. A push with action
buttons, or a `market` push (a time-critical signal: late is misleading), is never spooled.

Telemetry. Every request is counted when a `platform_kit.http.RequestCounter` is passed (label
`label`, default ``ntfy``). The transport's own silent paths are counted in `stats` and rendered by
`render_lines(metric)`: ``spool_write_failed`` (a spool or digest write fell back to a post),
``ledger_write_failed`` (an accepted push the send ledger did not see) and ``quota_probe_blind``
(the quota probe could not answer, so the reserve check failed open).

Nothing raises out of `publish`: a push failure is an `Outcome`, never an exception in the caller.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final
from zoneinfo import ZoneInfo

import httpx

from platform_kit.http import RequestCounter, counted_transport

from . import spool
from .policy import DEFER_NIGHT, HOLD_CAP, HOLD_RESERVE, PUSH
from .types import Outcome

if TYPE_CHECKING:
    from .policy import NtfyPolicy

log: logging.Logger = logging.getLogger("platform_kit.notify.ntfy")

#: The transport's own silent paths, the `event` label of `render_lines`.
EVENTS: Final = ("spool_write_failed", "ledger_write_failed", "quota_probe_blind")

#: severity -> ntfy priority (1 min .. 5 max). A consumer passes its own map to replace it.
DEFAULT_PRIORITIES: Final[Mapping[str, str]] = {
    "act_now": "5",
    "heads_up": "4",
    "fyi": "2",
    "high": "4",
    "default": "3",
}
#: severity -> tier when no tier is given. Nothing maps to p1: waking someone is always explicit.
DEFAULT_SEVERITY_TIERS: Final[Mapping[str, str]] = {
    "act_now": "p2",
    "heads_up": "p2",
    "high": "p2",
    "fyi": "p3",
    "default": "p3",
}
_PROBE_TIMEOUT_CAP_S: Final = 3.0


@dataclass(frozen=True)
class NtfyConfig:
    """Where and as whom a transport posts. An empty `topic` disables it (every publish is DISABLED)."""

    base_url: str
    topic: str
    publisher: str
    market_publisher: str
    topic_urgent: str = ""
    topic_market: str = ""
    state_dir: Path | None = None
    timeout_s: float = 10.0
    click_url: str = ""
    connect_retries: int = 1
    quota_ttl_s: float = 60.0
    header_fallback: str = "notice"
    priorities: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_PRIORITIES))
    severity_tiers: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_SEVERITY_TIERS))


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class NtfyTransport:
    """The `Transport` over one ntfy server. `inner` replaces the HTTP transport (tests pass an
    `httpx.MockTransport`); `now` is the clock seam (an aware datetime)."""

    def __init__(
        self,
        config: NtfyConfig,
        policy: NtfyPolicy,
        *,
        counter: RequestCounter | None = None,
        label: str = "ntfy",
        inner: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], dt.datetime] = _utcnow,
    ) -> None:
        self._cfg = config
        self._policy = policy
        self._base = config.base_url.rstrip("/")
        self._topic = config.topic.strip()
        self._topic_urgent = config.topic_urgent.strip() or (f"{self._topic}-p1" if self._topic else "")
        self._topic_market = config.topic_market.strip() or self._topic
        self._state = config.state_dir
        self._zone = ZoneInfo(policy.night_tz)
        self._counter = counter
        self._label = label
        self._inner = inner
        self._now = now
        self._quota: tuple[float, int | None] | None = None
        self._lock = threading.Lock()
        self.stats: Counter[str] = Counter()

    # -- telemetry ---------------------------------------------------------------------------

    def _event(self, name: str) -> None:
        with self._lock:
            self.stats[name] += 1

    def render_lines(self, metric: str) -> list[str]:
        """Prometheus text lines for `stats`: one series per event that happened (absent = never)."""
        with self._lock:
            snap = dict(self.stats)
        if not snap:
            return []
        out = [f"# HELP {metric} ntfy transport paths that degraded silently, by event", f"# TYPE {metric} counter"]
        out += [f'{metric}{{event="{e}"}} {snap[e]}' for e in EVENTS if e in snap]
        return out

    # -- the pieces --------------------------------------------------------------------------

    def disabled(self) -> bool:
        return not self._topic

    def tier_for(self, severity: str, tier: str | None) -> str:
        """The explicit tier, else the severity map's, else p3."""
        return tier or self._cfg.severity_tiers.get(severity, "p3")

    def _safe(self, value: str) -> str:
        return spool.header_safe(value, fallback=self._cfg.header_fallback)

    def _fired(self) -> str:
        return self._now().astimezone(self._zone).strftime("%H:%M")

    def _sink(self) -> bool:
        """A sink is a state dir this process can WRITE: a read-only mount must post, not hold."""
        return self._state is not None and self._state.is_dir() and os.access(self._state, os.W_OK)

    def _has_state(self) -> bool:
        return self._state is not None and self._state.is_dir()

    def _client(self, timeout_s: float) -> httpx.AsyncClient:
        inner = self._inner or httpx.AsyncHTTPTransport(retries=self._cfg.connect_retries)
        transport = counted_transport(self._label, self._counter, inner) if self._counter else inner
        return httpx.AsyncClient(timeout=timeout_s, transport=transport)

    async def _quota_remaining(self) -> int | None:
        """Messages the server says this source has left today; None when the probe cannot answer."""
        mono = time.monotonic()
        if self._quota is not None and mono - self._quota[0] < self._cfg.quota_ttl_s:
            return self._quota[1]
        remaining: int | None = None
        try:
            async with self._client(min(self._cfg.timeout_s, _PROBE_TIMEOUT_CAP_S)) as client:
                resp = await client.get(f"{self._base}{self._policy.account_path}")
            if resp.status_code // 100 == 2:
                remaining = int(resp.json()["stats"]["messages_remaining"])
        except Exception as exc:  # any probe fault is "unknown", which fails open
            log.debug("ntfy quota probe failed: %s", exc)
        if remaining is None:
            self._event("quota_probe_blind")
        self._quota = (mono, remaining)
        return remaining

    def _digest(self, title: str, body: str) -> bool:
        if self._state is None or not self._has_state():
            return False
        ok = spool.append_digest(self._state / self._policy.digest_file, fired=self._fired(), title=title, body=body)
        if not ok:
            self._event("spool_write_failed")
        return ok

    def _defer(self, state: Path, title: str, body: str, priority: str, tags: str) -> bool:
        push = spool.SpooledPush(title, priority, tags, self._fired(), body)
        ok = spool.write_msg(state / self._policy.deferred_dir, push)
        if not ok:
            self._event("spool_write_failed")
        return ok

    async def _hold(
        self, tier: str, title: str, body: str, priority: str, tags: str, *, market: bool
    ) -> tuple[Outcome, str | None] | None:
        """A p1/p2 push that should NOT post now, per the policy: SPOOLED_NIGHT, or HELD_RESERVE
        with the reason (cap reached, or the quota inside its reserve). None = post it. Decides
        blind first and probes the quota only when the answer could move."""
        pol = self._policy
        pub = self._cfg.market_publisher if market else self._cfg.publisher
        state = self._state if self._has_state() else None
        sink, can_defer = self._sink(), not market and state is not None
        sent = spool.ledger_count(self._state, pol, pub, self._now()) if self._state is not None else 0
        hour = self._now().astimezone(self._zone).hour

        async def judge(defer: bool) -> tuple[str, int | None]:
            left = None
            # An unreadable ledger counts as 0 sent: the cap fails open, like the probe.
            d = pol.decide(tier, pub, sent or 0, None, hour, defer, sink)
            if d == PUSH and pol.wants_probe(tier, pub, sink):
                left = await self._quota_remaining()
                d = pol.decide(tier, pub, sent or 0, left, hour, defer, sink)
            return d, left

        decision, left = await judge(can_defer)
        if decision == DEFER_NIGHT:
            if state is not None and self._defer(state, title, body, priority, tags):
                return Outcome.SPOOLED_NIGHT, None
            decision, left = await judge(False)  # the night spool failed: judge it as a push
        if decision == HOLD_CAP:
            why = f"publisher cap {pol.cap} reached"
            line = f"{pub}: daily cap {pol.cap} pushes reached"
        elif decision == HOLD_RESERVE:
            why = line = f"quota reserve, {left} left"
        else:
            return None
        if not self._digest(f"{title} [not pushed: {line}]", body):
            return None  # nowhere to hold it: post anyway
        log.warning("ntfy push held to digest: publisher=%s %s", pub, why)
        return Outcome.HELD_RESERVE, why

    def _retry_later(self, push: spool.SpooledPush, detail: str, *, unspoolable: str | None) -> tuple[Outcome, str]:
        """FAILED becomes SPOOLED_RETRY when the drain can carry it; the cause stays in the detail."""
        if unspoolable:
            return Outcome.FAILED, f"{detail} -> not spooled ({unspoolable})"
        if self._state is not None and self._sink():
            if spool.write_msg(self._state / self._policy.undelivered_dir, push):
                return Outcome.SPOOLED_RETRY, f"{detail} -> spooled for the drain"
            self._event("spool_write_failed")
        return Outcome.FAILED, f"{detail} -> not spooled (no writable spool)"

    async def _post(self, url: str, body: str, headers: dict[str, str]) -> tuple[str, str | None]:
        """One POST -> ("sent", None) | ("later", detail) | ("failed", detail). Never raises.
        The transport retries a refused CONNECT only (nothing was sent, so nothing double-posts)."""
        try:
            async with self._client(self._cfg.timeout_s) as client:
                resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
        except httpx.TransportError as exc:
            log.warning("ntfy push failed: %s", exc)
            return "later", f"{exc.__class__.__name__}: {str(exc)[:160]}"
        except (httpx.HTTPError, UnicodeError) as exc:
            log.warning("ntfy push failed: %s", exc)
            return "failed", f"{exc.__class__.__name__}: {str(exc)[:160]}"
        if resp.status_code // 100 == 2:
            return "sent", None
        log.warning("ntfy push non-2xx: %s %s", resp.status_code, resp.text[:200])
        return ("later" if resp.status_code >= 500 else "failed"), f"HTTP {resp.status_code}"

    def _headers(self, title: str, priority: str, tags: str, actions: list[str] | None) -> dict[str, str]:
        """Every header value made header-safe, here, where the headers are built."""
        headers = {"Title": self._safe(title), "Priority": priority}
        if tags:
            headers["Tags"] = self._safe(tags)
        if actions:
            headers["Actions"] = self._safe("; ".join(actions))
        if self._cfg.click_url.strip():
            headers["Click"] = self._safe(self._cfg.click_url.strip())
        return headers

    def _ledger(self, publisher: str, priority: str) -> None:
        """One line per ACCEPTED push in the shared send ledger; a failed write is counted, never raised."""
        if self._state is None or not self._has_state():
            return
        if not spool.ledger_add(self._state, self._policy, publisher, priority, self._now()):
            self._event("ledger_write_failed")

    # -- the Transport -----------------------------------------------------------------------

    async def publish(
        self,
        *,
        title: str,
        body: str,
        severity: str,
        tags: list[str] | None = None,
        tier: str | None = None,
        market: bool = False,
        actions: list[str] | None = None,
    ) -> tuple[Outcome, str | None]:
        """Publish one push and say what happened: (outcome, detail). Never raises."""
        if self.disabled():
            return Outcome.DISABLED, None
        t = self.tier_for(severity, tier)
        tag_s = ",".join(tags) if tags else ""
        if t == "p3":
            if self._digest(title, body):
                return Outcome.DIGEST, None
            priority, topic = "2", self._topic  # no digest spool: post low, now (fail-open)
        elif t == "p1":
            priority, topic = "5", self._topic_urgent or self._topic
        else:
            priority = self._cfg.priorities.get(severity, "3")
            topic = self._topic_market if market else self._topic
        if t != "p3":
            held = await self._hold(t, title, body, priority, tag_s, market=market and t == "p2")
            if held is not None:
                return held
        headers = self._headers(title, priority, tag_s, actions)
        status, detail = await self._post(f"{self._base}/{topic}", body, headers)
        if status == "sent":
            self._ledger(self._cfg.market_publisher if market else self._cfg.publisher, priority)
            return Outcome.SENT, None
        if status == "later":
            unspoolable = "market push" if market else "action buttons" if actions else None
            push = spool.SpooledPush(title, priority, tag_s, self._fired(), body, topic=topic)
            return self._retry_later(push, detail or "", unspoolable=unspoolable)
        return Outcome.FAILED, detail
