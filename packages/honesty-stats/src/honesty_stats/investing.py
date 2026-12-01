"""Alpha-investing: a finite error budget that every look spends and only a gated discovery refills.

Foster and Stine (2008), "alpha-investing: a procedure for sequential control of expected false
discoveries", JRSS B 70(2). A session that may examine any number of slices finds one that clears a
bar by chance; holding a wealth of error budget makes each look cost, and a session that has spent it
must stop. It bounds the false discoveries across the whole session, which a per-family deflation
(one search at a time) cannot see.

`AlphaInvesting` is the wealth ledger:

- each test invests `phi = spend_frac * wealth` (a geometric draw-down) and would run at level
  `phi / (1 + phi)`;
- a rejection earns the payout `alpha` back. The CALLER decides what a rejection is (for example a
  family whose overfitting gate promoted it); the ledger never sees a p-value, so a bare look can
  only cost;
- at or below `floor` the wealth is spent and `can_test()` is False.

`online-fdr` 1.0.0 was checked: its `Gai` (generalized alpha-investing) decides each test itself
from a p-value and spends on a SAFFRON gamma sequence, so it cannot take an externally gated
rejection and would return different wealth for the same history.

Invariants:
    - Pure, standard library only, deterministic (no clock, no randomness).
    - A look count is at least 1 per test.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The note a spent ledger carries unless the caller passes its own.
SPENT_NOTE = "alpha wealth spent: a further test would inflate the false discoveries"


@dataclass(frozen=True, slots=True)
class InvestingState:
    """A snapshot of the ledger after the tests so far.

    Attributes:
        wealth: The wealth left, rounded to 6 places.
        tests: Wealth-spending decisions (a searched family is one).
        looks: Slices examined (a family of K variants is K looks); the honesty count.
        rejections: Tests that earned the payout back.
        next_alpha: The level the next test would run at, `phi / (1 + phi)`, rounded to 6 places.
        can_test: False once the wealth is at or below the floor.
        alpha: The payout per rejection (and the initial wealth).
        exhausted_note: None while a test is allowed; the ledger's spent note once it is not.
    """

    wealth: float
    tests: int
    looks: int
    rejections: int
    next_alpha: float
    can_test: bool
    alpha: float
    exhausted_note: str | None


@dataclass(slots=True)
class AlphaInvesting:
    """The Foster-Stine wealth ledger of one session.

    Attributes:
        alpha: The target false-discovery level: the initial wealth and the payout per rejection.
        spend_frac: The fraction of the remaining wealth each test invests, in (0, 1].
        floor: At or below this wealth no further test is allowed.
        spent_note: The note `state()` carries once the wealth is spent.
        wealth: The wealth left; starts at `alpha` when not given.
        tests: Tests so far.
        looks: Looks so far.
        rejections: Rejections so far.
    """

    alpha: float
    spend_frac: float
    floor: float
    spent_note: str = SPENT_NOTE
    wealth: float | None = None
    tests: int = 0
    looks: int = 0
    rejections: int = 0

    def __post_init__(self) -> None:
        if not 0.0 < self.alpha < 1.0:
            raise ValueError(f"alpha must be in (0, 1), got {self.alpha}")
        if not 0.0 < self.spend_frac <= 1.0:
            raise ValueError(f"spend_frac must be in (0, 1], got {self.spend_frac}")
        if self.floor < 0.0:
            raise ValueError(f"floor must be >= 0, got {self.floor}")
        if self.wealth is None:
            self.wealth = self.alpha

    def _wealth(self) -> float:
        assert self.wealth is not None  # set in __post_init__
        return self.wealth

    def _phi(self) -> float:
        return self.spend_frac * self._wealth()

    def next_alpha(self) -> float:
        """Return the level the next test would run at: `phi / (1 + phi)`."""
        phi = self._phi()
        return phi / (1.0 + phi)

    def can_test(self) -> bool:
        """Return whether the wealth is still above the floor."""
        return self._wealth() > self.floor

    def invest(self, *, reject: bool, n_looks: int = 1) -> InvestingState:
        """Spend on one test and return the state after it.

        Args:
            reject: True only for a discovery the caller's own gate accepted; it earns `alpha` back.
            n_looks: How many slices this test examined (K for a family of K variants); counted as at
                least 1.

        Returns:
            The state after the test.
        """
        phi = self._phi()
        self.wealth = self._wealth() - phi
        self.tests += 1
        self.looks += max(1, n_looks)
        if reject:
            self.wealth += self.alpha
            self.rejections += 1
        return self.state()

    def state(self) -> InvestingState:
        """Return a frozen snapshot of the ledger."""
        ok = self.can_test()
        return InvestingState(
            wealth=round(self._wealth(), 6),
            tests=self.tests,
            looks=self.looks,
            rejections=self.rejections,
            next_alpha=round(self.next_alpha(), 6),
            can_test=ok,
            alpha=self.alpha,
            exhausted_note=None if ok else self.spent_note,
        )
