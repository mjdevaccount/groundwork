"""The kill rule of a directional read, stdlib only.

A read that claims a direction must say what proves it wrong, in terms a tape can execute: a
price `level`, a `margin` beyond it, the `kill_side` the price must cross, and a `deadline` after
which the read has expired rather than failed. `Invalidation` is that clause; nothing about it
needs discretion.

- `validate()` is the grammar: a concrete level and margin, a known side, a timezone-aware clock.
  It raises `InvalidationError`, whose `reason` names the first missing piece.
- `crossed(price)` is the price leg alone: the price is STRICTLY beyond `kill_price` on the kill
  side (`price < level - margin` for `below`, `price > level + margin` for `above`); touching the
  kill price is not a kill.
- `breached(price, at)` is the whole rule: crossed, before the deadline. At or after the deadline
  the read has expired, never failed; with no deadline only the price leg applies.
- `from_mapping` reads the clause from a plain mapping (`level`, `margin`, `kill_side`, and the
  deadline under a key the caller names, as a datetime or an ISO-8601 string) and validates it.

A number is an `int` or a `float` and finite; a `bool` is not a number. Library checked: the
backtesting frameworks (backtrader, vectorbt, NautilusTrader) express a stop as an ORDER against
a broker, not as a falsification clause carried with a read, and none ships a standalone rule.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args

from market_ports.errors import MarketPortsError

__all__ = ["Invalidation", "InvalidationError", "KillSide"]

#: The side the price must cross for the read to be wrong.
KillSide = Literal["above", "below"]
_SIDES: frozenset[str] = frozenset(get_args(KillSide))


class InvalidationError(MarketPortsError, ValueError):
    """An invalidation clause is not concrete: the read it belongs to cannot be falsified.

    Attributes:
        reason: the first missing piece, phrased to follow the word "invalidation"
            (`lacks a concrete level`, `lacks a concrete margin`, `lacks kill_side`,
            `lacks the clock`, `has an unreadable clock`, `has a naive clock`).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"invalidation {reason}")
        self.reason: str = reason


def _is_number(x: object) -> bool:
    if not isinstance(x, int | float) or isinstance(x, bool):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:  # an int too large for a float is no price
        return False


def _read_clock(value: object) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value)
        except ValueError:
            raise InvalidationError("has an unreadable clock") from None
    raise InvalidationError("has an unreadable clock")


@dataclass(frozen=True, slots=True)
class Invalidation:
    """One read's kill rule: a close beyond `level` by `margin` on `kill_side` before `deadline`.

    Attributes:
        level: the price the read is anchored to.
        margin: how far beyond `level` the price must go to kill the read (non-negative).
        kill_side: `above` or `below`: the side whose crossing kills the read.
        deadline: when the read expires (timezone-aware); None only for a caller that executes
            the price leg alone, and `validate()` refuses it.
    """

    level: float
    margin: float
    kill_side: KillSide
    deadline: dt.datetime | None = None

    def _check_price_leg(self) -> None:
        if not _is_number(self.level):
            raise InvalidationError("lacks a concrete level")
        if not _is_number(self.margin) or self.margin < 0:
            raise InvalidationError("lacks a concrete margin")
        if self.kill_side not in _SIDES:
            raise InvalidationError("lacks kill_side")

    def validate(self) -> None:
        """Raise `InvalidationError` unless the clause is concrete: level, margin, side, clock.

        The checks run in that order and the error names the first that fails.
        """
        self._check_price_leg()
        if self.deadline is None:
            raise InvalidationError("lacks the clock")
        if self.deadline.utcoffset() is None:
            raise InvalidationError("has a naive clock")

    @property
    def kill_price(self) -> float:
        """The price the kill side is measured from: `level - margin` below, `level + margin` above."""
        return self.level - self.margin if self.kill_side == "below" else self.level + self.margin

    def crossed(self, price: float) -> bool:
        """Whether `price` is strictly beyond `kill_price` on the kill side (the price leg only).

        An unknown side never kills. Level and margin are assumed numbers: run it on a clause from
        `from_mapping` or one that passed `validate()`.
        """
        if self.kill_side == "below":
            return price < self.level - self.margin
        if self.kill_side == "above":
            return price > self.level + self.margin
        return False

    def expired(self, at: dt.datetime) -> bool:
        """Whether `at` is at or after the deadline (False when there is no deadline)."""
        return self.deadline is not None and at >= self.deadline

    def breached(self, price: float, at: dt.datetime) -> bool:
        """Whether `price` at `at` kills the read: crossed, and the read has not expired."""
        return not self.expired(at) and self.crossed(price)

    @classmethod
    def from_mapping(cls, clause: Mapping[str, Any], *, deadline_key: str | None = "deadline") -> Invalidation:
        """Read and validate a clause held as a mapping.

        Args:
            clause: holds `level`, `margin` and `kill_side`, and the deadline under `deadline_key`
                as a datetime or an ISO-8601 string. Other keys are ignored.
            deadline_key: where the deadline is; None reads the price leg only (no deadline, no
                clock check), for a caller that runs its own clock.

        Returns:
            The clause, with `level` and `margin` as floats.

        Raises:
            InvalidationError: the clause is not concrete (see `validate`); an unparseable or
                naive deadline is refused too.
        """
        level: Any = clause.get("level")
        margin: Any = clause.get("margin")
        side: Any = clause.get("kill_side")
        cls(level, margin, side)._check_price_leg()  # the types are unknown until checked here
        inv = cls(float(level), float(margin), side)
        if deadline_key is None:
            return inv
        raw = clause.get(deadline_key)
        if raw is None:
            raise InvalidationError("lacks the clock")
        inv = cls(inv.level, inv.margin, inv.kill_side, _read_clock(raw))
        inv.validate()
        return inv
