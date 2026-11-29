"""requeue_failed -- put a failed write batch back for the next flush, bounded. Stdlib only, no I/O.

The shape it serves: a writer thread drains a set of dirty keys and a buffer of append-only rows
BEFORE it attempts the write, so a failed write would otherwise discard the drained rows. The keys
self-heal (the next flush rebuilds each key's payload from live state), but the rows are simply
gone, and they go exactly when the database is stressed: a silent hole that a reader later takes
for a quiet period. This is the pure re-merge, with a bound so a dead database cannot grow the
buffer without limit.

The caller holds whatever lock guards the two buffers: this mutates them. The buffer is a `list`
(prepend and head-drop are slice operations; a `deque` has none).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

K = TypeVar("K")
T = TypeVar("T")


def requeue_failed(  # noqa: UP047 -- the 3.11 floor
    pending: set[K],
    buffer: list[T],
    failed_keys: Iterable[K],
    failed_items: Sequence[T],
    *,
    max_items: int,
) -> int:
    """Re-merge a failed flush into the pending buffers. Returns the items DROPPED (0 = all kept).

    - Keys: re-marked pending. A payload rebuilt from live state at the next flush is the NEWER
      state, so a retry never resurrects a stale value.
    - Items: PREPENDED in their order, so the retried items sit ahead of anything buffered during
      the failed attempt.
    - Bound: when the buffer then holds more than `max_items`, the OLDEST are dropped first and
      counted. On a long outage the buffer degrades to a trailing window instead of eating memory;
      the caller logs the count loudly.
    """
    if max_items < 0:
        raise ValueError(f"max_items must be >= 0, got {max_items!r}")
    pending |= set(failed_keys)
    buffer[:0] = failed_items
    dropped = len(buffer) - max_items
    if dropped > 0:
        del buffer[:dropped]
        return dropped
    return 0
