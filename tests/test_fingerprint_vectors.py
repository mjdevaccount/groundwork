"""learn_kit.identity and platform_kit.stamp hash the same canonical JSON to the same digest.

learn-kit's core may not import platform-kit (the `learn` import contract), so `identity` carries its
own two lines of `hashlib` over `json.dumps(sort_keys=True, separators=(",", ":"))`. A consumer moving
a persisted test fingerprint from one to the other must get the same digest, or every stored
fingerprint stops matching (a re-test would no longer be recognised as one). This pins the two equal
on fixed vectors, and pins one literal so a change to BOTH cannot pass unnoticed.
"""

from __future__ import annotations

import pytest

from learn_kit import identity
from platform_kit import stamp

VECTORS: list[dict[str, object]] = [
    {},
    {"analysis": "two-sample t"},
    {"symbol": "*", "analysis": "Rank IC  ", "conditions": ["a > 1", "b"], "exclusions": None, "sample_size": 200},
    {"z": "Ünïcode — dash", "a": ("x", ("y", None)), "m": True},
]


@pytest.mark.parametrize("fields", VECTORS)
def test_identity_equals_the_stamp_over_the_normalized_fields(fields: dict[str, object]) -> None:
    normalized = {k: identity.normalize(v) for k, v in fields.items()}
    assert identity.fingerprint(fields) == stamp.fingerprint(normalized, n=64)


def test_a_literal_pins_both() -> None:
    assert identity.fingerprint({"analysis": "two-sample t"}) == (
        "f869c9aa492a4502699294e2663e53e7a98958c9c4c5fb7d9804f23b83494f55"
    )
