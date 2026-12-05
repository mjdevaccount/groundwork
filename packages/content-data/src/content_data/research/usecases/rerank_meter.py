"""rerank_meter -- the rerank port, COUNTED, so a degraded ranking is visible from outside.

Search, fetch and knowledge all FAIL OPEN on a rerank error (engine order, a page prefix, bm25
order: unranked results still answer) -- and each handler marks `degraded()` on a work unit. But a
middleware serves HTTP, not work units, so that mark lands nowhere: without this meter a rerank
outage would leave every search quietly unranked and every probe green.

So the composition root wraps the one rerank callable in this meter and renders it as
`research_rerank_calls_total{outcome="ok|failed"}`, an in-process counter (a restart resets it;
Prometheus' rate() reads that as a counter reset). The consumer's alert rules page on the failed
share. The meter re-raises: the fallback decision stays the usecase's.
"""

from __future__ import annotations

import threading

from content_data.research.usecases.ports import Rerank


class MeteredRerank:
    def __init__(self, inner: Rerank):
        self._inner = inner
        self._lock = threading.Lock()
        self._counts = {"ok": 0, "failed": 0}

    def __call__(self, query: str, docs: list[str], timeout_s: float) -> list[float]:
        try:
            out = self._inner(query, docs, timeout_s)
        except Exception:
            self._count("failed")
            raise
        self._count("ok")
        return out

    def _count(self, outcome: str) -> None:
        with self._lock:
            self._counts[outcome] += 1

    def metrics(self) -> str:
        with self._lock:
            counts = dict(self._counts)
        return (
            "\n".join(
                [
                    "# HELP research_rerank_calls_total rerank calls since process start, by outcome "
                    "(a failed call left its results unranked: the usecases fail open)",
                    "# TYPE research_rerank_calls_total counter",
                    *(f'research_rerank_calls_total{{outcome="{k}"}} {v}' for k, v in counts.items()),
                ]
            )
            + "\n"
        )
