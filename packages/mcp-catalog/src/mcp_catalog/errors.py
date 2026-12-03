"""The three outcomes every check and writer reports, and the finding row.

A check that could not look is never a clean pass: it raises `Blind` and the command exits 2. A
writer whose input the catalog does not describe raises `Refused`, exits 1 and writes nothing.
"""

from __future__ import annotations

from typing import NamedTuple

#: Exit codes: clean, findings (or a refused write), could not look.
EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_BLIND = 2


class Blind(Exception):
    """Could not look: the caller exits 2 with this message, never a clean 0."""


class Refused(Exception):
    """The catalog refuses a write: the caller exits 1 and the target file is untouched.

    `bare` asks the caller to print the message alone, with no `REFUSED` prefix: a command whose
    output another program reads (`render`) keeps its stderr to the reason.
    """

    def __init__(self, message: str, *, bare: bool = False) -> None:
        """A refusal with `message`; `bare` drops the caller's prefix."""
        super().__init__(message)
        self.bare = bare


class Finding(NamedTuple):
    """One finding: a stable `key` (what the baseline holds) and the message a person reads."""

    key: str
    message: str
