"""A test's identity: the fingerprint that says two registrations are the same test.

A registry of tests run (and of hypotheses that died) has to answer "has this test been run?"
exactly, before a re-test spends a trial. The answer is a sha256 over the canonical form of the
fields that MAKE a test the same test: what is measured, how, on what population, with which
exclusions. Which fields those are is the caller's (pass only them): prose such as the hypothesis or
a run's name belongs outside, because rephrasing a claim or renaming a run is the commonest way the
same test comes back looking new.

Canonical form: each value casefolded with its whitespace collapsed (a list or tuple joined with
`|`, None the empty string), then JSON with sorted keys and no spaces (`sort_keys=True`,
`separators=(",", ":")`), so field order, capitalisation and incidental spacing never mint a new
test. That JSON is the same canonical JSON as `platform_kit.stamp.fingerprint`, and a cross-package
test pins the two digests equal; this module re-implements the two lines of `hashlib` rather than
depend on platform-kit, which the learn contract keeps out of the core.

Invariants:
    - Pure, standard library only.
    - A registration whose required field is blank has no identity (None): hashing the empty string
      would make every vague registration an exact match for every other one.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def normalize(value: object) -> str:
    """Return `value`'s canonical string: casefolded, whitespace collapsed, a list or tuple joined with `|`.

    A set or frozenset has no order, so its members are normalised and SORTED before the join (its
    `str()` follows the process's hash seed, which would give one test a different digest per run).
    Anything else is its `str()`, normalised.

    Args:
        value: Any field value; None is the empty string.

    Returns:
        The canonical string. Never raises.
    """
    if value is None:
        return ""
    if isinstance(value, list | tuple):
        return "|".join(normalize(item) for item in value)
    if isinstance(value, set | frozenset):
        return "|".join(sorted(normalize(item) for item in value))
    return " ".join(str(value).split()).casefold()


def fingerprint(fields: Mapping[str, object], *, required: Sequence[str] = ()) -> str | None:
    """Return the sha256 hex digest of a test's canonical identity, or None when it has none.

    Args:
        fields: The identity fields only, name to value (values are normalised here).
        required: Fields that must be non-blank once normalised; a field absent from `fields` is blank.

    Returns:
        The 64-character digest, or None when a required field is blank.
    """
    canonical = {str(name): normalize(value) for name, value in fields.items()}
    if any(not canonical.get(name) for name in required):
        return None
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


__all__ = ["fingerprint", "normalize"]
