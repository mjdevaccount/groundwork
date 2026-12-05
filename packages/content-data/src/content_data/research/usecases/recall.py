"""recall -- a research loop's two LOCAL lookups: the signals archive and the server's own memory.

Both are FTS candidates -> rerank -> AGE DECAY (half-life 7 days: a week-old item needs twice the
relevance of a fresh one) -> budget. Measured before the decay: a 59-day-old headline outranked
yesterday's, and memory handed back priors 15-20 days old. Storage is
`repositories/{signals_fts_repo,memory_repo}.py`.

Both fail OPEN to "nothing found" (the model falls back to web search); a failed rerank keeps bm25
order for signals and drops recall to nothing for memory (an unranked prior is the dangerous kind),
each logged and reported through `degraded()` so a dead reranker is never silent.
"""

from __future__ import annotations

import calendar
import contextlib
import json
import time
from collections.abc import Iterable
from typing import Any

import structlog

from content_data.observe import degraded
from content_data.research.domain.text import item_codes_line, signal_day
from content_data.research.repositories.memory_repo import MemoryRepo, question_key
from content_data.research.repositories.signals_fts_repo import SignalsFtsRepo
from content_data.research.usecases.ports import Rerank

log: Any = structlog.get_logger("research.recall")

HALF_LIFE_D = 7.0
RERANK_TIMEOUT_S = 20.0
SIGNALS_BUDGET = 5000  # chars per search_signals call
SIGNALS_MIN_RECENT = 50  # the tool is offered only with this many events in 7 days
SIGNALS_RERANK_OVER = 4  # fewer candidates keep bm25 order
MEMORY_RECALL_N = 3  # prior findings injected per request
MEMORY_MIN_SCORE = 0.15  # relevance floor: un-floored recall injected stale priors into ~900 requests


def decayed(score: float, age_days: float) -> float:
    """`score` halved every HALF_LIFE_D days of age. Pure."""
    return float(score * (0.5 ** (max(0.0, age_days) / HALF_LIFE_D)))


def _age_days_iso(ts: str | None, now: float) -> float:
    """Days since an ISO-8601 UTC stamp; 30 when unparseable. calendar.timegm, NEVER time.mktime (which
    reads the struct as LOCAL time: every age came out ~5 h negative on a UTC-5 host)."""
    try:
        return (now - calendar.timegm(time.strptime((ts or "")[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400
    except ValueError:
        return 30.0


class SignalsSearch:
    def __init__(self, repo: SignalsFtsRepo, rerank: Rerank):
        self.repo = repo
        self.rerank = rerank

    def ready(self) -> bool:
        """Offer search_signals only when the shadow holds enough recent events."""
        n = self.repo.recent_count(7)
        return n is not None and n >= SIGNALS_MIN_RECENT

    def search(
        self,
        query: str,
        ticker: str | None = None,
        event_class: str | None = None,
        since_days: int | None = 7,
        budget: int = SIGNALS_BUDGET,
    ) -> str:
        """SOURCE-tagged archived events, most relevant (age-decayed) first; '' when nothing matches."""
        rows = self.repo.candidates(query, ticker=ticker, event_class=event_class, since_days=since_days or 7)
        if not rows:
            return ""
        order = list(range(len(rows)))
        if len(rows) > SIGNALS_RERANK_OVER:
            try:
                scores = self.rerank(
                    query or ticker or "",
                    [f"{r[0] or ''} - {(r[1] or '')[:600]}" for r in rows],
                    RERANK_TIMEOUT_S,
                )
                now = time.time()
                order.sort(key=lambda i: decayed(scores[i], _age_days_iso(rows[i][6], now)), reverse=True)
            except Exception as exc:  # fail open to bm25 order: unranked headlines still answer
                log.warning("research_signals_rerank_failed", err=repr(exc)[:200])
                degraded(f"research signals rerank failed, bm25 order kept: {exc!r}"[:200])
        out: list[str] = []
        used = 0
        for i in order:
            headline, body, url, klass, item_codes, pub, fetched = rows[i]
            tag = "filing" if klass == "filing" else "news"
            entry = f"SOURCE: {url or '-'} ({tag}, published {signal_day(pub, fetched)})\n{headline or '-'}\n"
            with contextlib.suppress(ValueError):  # a malformed item list drops the codes line, the event stays
                entry += item_codes_line(json.loads(item_codes or "[]"))
            if body:
                entry += body[:600].rstrip() + "\n"
            if out and used + len(entry) > budget:
                continue
            out.append(entry)
            used += len(entry)
            if used >= budget:
                break
        return "\n".join(out)


class MemoryRecall:
    def __init__(self, repo: MemoryRepo, rerank: Rerank):
        self.repo = repo
        self.rerank = rerank

    def recall(self, question: str) -> list[tuple[str, str, str]]:
        """Up to MEMORY_RECALL_N `(age, question, answer)` priors that clear the relevance floor,
        age-decayed, one per distinct question. [] on no match or any failure (fail open)."""
        rows = self.repo.candidates(question)
        if not rows:
            return []
        try:
            # 1400 chars: the reranker's 512-token window; at 700 the back half of each answer was invisible.
            scores = self.rerank(question, [f"Q: {r[1]}\nA: {r[2][:1400]}" for r in rows], RERANK_TIMEOUT_S)
        except Exception as exc:  # an unranked prior is exactly the dangerous kind: recall nothing
            log.warning("research_memory_rerank_failed", err=repr(exc)[:200])
            degraded(f"research memory rerank failed, no priors recalled: {exc!r}"[:200])
            return []
        now = time.time()
        order = sorted(
            (i for i in range(len(rows)) if scores[i] >= MEMORY_MIN_SCORE),
            key=lambda i: decayed(scores[i], (now - (rows[i][0] or now)) / 86400),
            reverse=True,
        )
        picked: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for i in order:
            ts, q, a = rows[i]
            key = question_key(q or "")
            if key in seen:
                continue
            seen.add(key)
            picked.append((_age(now - (ts or now)), q, a))
            if len(picked) >= MEMORY_RECALL_N:
                break
        return picked

    def store(self, model: str, question: str, answer: str, fetched: Iterable[str] | None = None) -> None:
        self.repo.store(model, question, answer, fetched)


def _age(seconds: float) -> str:
    """`12m` / `3h` / `2d`, the form the recalled block shows the model."""
    hours = max(0.0, seconds) / 3600
    if hours < 1:
        return f"{int(max(1.0, hours * 60))}m"
    return f"{hours:.0f}h" if hours < 48 else f"{hours / 24:.0f}d"
