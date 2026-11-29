"""learn_kit.identity and platform_kit.stamp hash the same canonical JSON to the same digest.

learn-kit's core may not import platform-kit (the `learn` import contract), so `identity` carries its
own two lines of `hashlib` over `json.dumps(sort_keys=True, separators=(",", ":"))`. A consumer moving
a persisted test fingerprint from one to the other must get the same digest, or every stored
fingerprint stops matching (a re-test would no longer be recognised as one). Each vector pairs raw
fields with their canonical form WRITTEN OUT BY HAND (not computed by `identity.normalize`), so a
change to the normalisation goes red here as surely as a change to the JSON or the hash; one literal
digest pins both sides at once.
"""

from __future__ import annotations

import pytest

from learn_kit import identity
from platform_kit import stamp

#: (raw fields, the canonical form a person reads off them).
VECTORS: list[tuple[dict[str, object], dict[str, str]]] = [
    ({}, {}),
    ({"analysis": "Two-Sample  T"}, {"analysis": "two-sample t"}),
    (
        {"scope": "*", "analysis": "Rank IC  ", "conditions": ["A > 1", "b"], "exclusions": None, "sample_size": 200},
        {"scope": "*", "analysis": "rank ic", "conditions": "a > 1|b", "exclusions": "", "sample_size": "200"},
    ),
    (
        {"z": "Ünïcode — DASH", "a": ("x", ("Y", None)), "m": True, "s": {"Beta", "alpha"}},
        {"z": "ünïcode — dash", "a": "x|y|", "m": "true", "s": "alpha|beta"},
    ),
    ({"street": "Straße  FLUSS"}, {"street": "strasse fluss"}),
]


@pytest.mark.parametrize(("fields", "canonical"), VECTORS)
def test_identity_equals_the_stamp_over_the_hand_canonical_form(
    fields: dict[str, object], canonical: dict[str, str]
) -> None:
    assert identity.fingerprint(fields) == stamp.fingerprint(canonical, n=64)


def test_a_literal_pins_both() -> None:
    raw = {"analysis": "Two-Sample  T"}
    want = "f869c9aa492a4502699294e2663e53e7a98958c9c4c5fb7d9804f23b83494f55"
    assert identity.fingerprint(raw) == want
    assert stamp.fingerprint({"analysis": "two-sample t"}, n=64) == want
