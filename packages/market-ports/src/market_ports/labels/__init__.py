"""Event-to-outcome labels over bars, stdlib only.

`forward` is the full walk (`label` over `SettlePolicy` conventions: entry, window edges, marks,
maturity, ties, early touches); `touch` holds the small excursion labels a caller with only a
`(ts, high, low)` path needs (`first_touch`, `signal_excursions`, `barrier_outcome`); `invalidation`
is a read's kill rule (`Invalidation`: a close beyond a level by a margin before a deadline).
"""

from market_ports.labels.forward import (
    Bar,
    BarrierFn,
    Barriers,
    Edges,
    Entry,
    Event,
    Horizon,
    Label,
    SettlePolicy,
    Span,
    Status,
    Tie,
    label,
    merge_spans,
    tape_spans,
)
from market_ports.labels.invalidation import Invalidation, InvalidationError, KillSide
from market_ports.labels.touch import Excursions, PathBar, barrier_outcome, first_touch, signal_excursions

__all__ = [
    "Bar",
    "BarrierFn",
    "Barriers",
    "Edges",
    "Entry",
    "Event",
    "Excursions",
    "Horizon",
    "Invalidation",
    "InvalidationError",
    "KillSide",
    "Label",
    "PathBar",
    "SettlePolicy",
    "Span",
    "Status",
    "Tie",
    "barrier_outcome",
    "first_touch",
    "label",
    "merge_spans",
    "signal_excursions",
    "tape_spans",
]
