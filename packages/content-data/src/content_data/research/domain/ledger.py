"""ledger -- the fields of one metered external call, declared ONCE.

`repositories.ledger_repo.LedgerRepo.write` stores them and `usecases.ports.Ledger` is the port a
usecase is handed; both take `(kind, provider, **LedgerFields)`, so the field list cannot drift
between the store and the port. Every field is optional: a refused call has no latency, a cache
hit no byte count.
"""

from __future__ import annotations

from typing import TypedDict


class LedgerFields(TypedDict, total=False):
    caller: str | None
    lane: str | None
    query: str | None
    url: str | None
    n_results: int | None
    engines: str | None
    latency_ms: int | None
    nbytes: int | None
    cache_hit: bool
    error: object
